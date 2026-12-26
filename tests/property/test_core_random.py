"""Random histories of joined routing cores (Section 7.3), with the properties of the TLA+ model.

A failure names its seed. `uv run pytest tests/property/test_core_random.py --seeds 7:8` runs
only number 7 again.
"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from random import Random

import pytest
from network import EAST, HUB, NOC, ROGUE, WEST, Network, offer, relationships

from abr.names import Capability
from abr.wire.messages import Role

APPLY, SRLINUX, DIAG = (
    Capability.parse(f"netops.example/{name}")
    for name in ("change.apply", "change.apply.srlinux", "diag.path")
)
OFFERS = [(APPLY, EAST), (APPLY, WEST), (SRLINUX, WEST), (DIAG, HUB), (DIAG, WEST)]
STEPS = 120

# The lab, with rogue as an ordinary domain
LAB = relationships(
    [(HUB, NOC), (HUB, EAST), (HUB, WEST), (HUB, ROGUE)], [(EAST, NOC), (NOC, ROGUE)]
)
# One more link, and everybody tells everybody everything: only the loop checks are left
LINKS = [(a, b) for a in LAB for b in LAB[a]] + [(EAST, WEST), (WEST, EAST)]
FLAT = {domain: {b: Role.PROVIDER for a, b in LINKS if a == domain} for domain in LAB}


def history(seed):
    """One random run, checked after every step and at the end. Gives the network and a count."""
    random = Random(seed)
    network = Network(LAB) if seed % 2 == 0 else Network(FLAT, leak_check=False)
    alive, down, messages = set(OFFERS), set(), 0
    for name, domain in OFFERS:
        offer(network[domain], domain, name)
    network.connect()
    for _ in range(STEPS):
        step = random.random()
        if step < 0.72:
            waiting = [way for way, queue in network.queues.items() if queue]
            if waiting:
                network.deliver(*random.choice(waiting))
                messages += 1
        elif step < 0.88:
            name, domain = random.choice(OFFERS)
            alive ^= {(name, domain)}
            if (name, domain) in alive:
                offer(network[domain], domain, name)
            else:
                network[domain].local_down(name)
        elif step < 0.97:
            link = random.choice(network.links)
            (network.connect if link in down else network.cut)(*([link] if link in down else link))
            down ^= {link}
        else:
            network.clock.advance(random.choice((1, 7, 25)))
            for core in network.cores.values():
                core.tick()
        for way in list(network.queues):
            if random.random() < 0.6:
                network.write(*way)
        check_paths(network)
    if down:
        network.connect(*sorted(down))
    messages += network.settle()
    check_paths(network)
    check_end(network, alive)
    return network, messages


def check_paths(network):
    """No best route has its own domain in it, or any domain twice."""
    for domain, core in network.cores.items():
        for name in (APPLY, SRLINUX, DIAG):
            if best := core.best_exact(name):
                path = best.path
                assert domain not in path, f"{domain} uses {path}"
                assert len(set(path)) == len(path), f"{domain} uses {path}"


def check_end(network, alive):
    """All and only those who may have a route have one, and it is the way that requests go."""
    for name in (APPLY, SRLINUX, DIAG):
        expected = may_have_a_route(network, {domain for what, domain in alive if what == name})
        for domain, core in network.cores.items():
            best = core.best_exact(name)
            assert bool(best) == (domain in expected), f"{domain} has for {name}: {best}"
            if best:
                way = follow(network, domain, name)
                assert way == best.path[::-1], f"{domain} has {best.path}, requests go {way}"
                origin = way[-1] if way else domain
                assert (name, origin) in alive, f"{domain} follows {name} to {origin}"
                newest = network[origin].best_exact(name).route.origin
                assert best.route.origin == newest, f"{domain} has an old route for {name}"


def follow(network, domain, name):
    """The domains that a request for this name passes from here on."""
    way = []
    while (best := network[domain].best_exact(name)) and best.via != domain and len(way) < 9:
        domain = best.via
        way.append(domain)
    return way


def may_have_a_route(network, origins):
    """Up any number of times, at most once sideways, then only down (Section 2.5)."""
    reached, todo = set(), [(domain, True) for domain in origins]
    while todo:
        domain, climbing = todo.pop()
        if (domain, climbing) in reached:
            continue
        reached.add((domain, climbing))
        for neighbor, policy in network[domain].config.neighbors.items():
            if climbing or policy.role is Role.PROVIDER:
                todo.append((neighbor, climbing and policy.role is Role.CUSTOMER))
    return {domain for domain, _ in reached}


@pytest.mark.timeout(300)
def test_random_histories(seeds):
    total = 0
    for seed in seeds:
        try:
            total += history(seed)[1]
        except Exception as error:
            raise AssertionError(f"seed {seed}: {type(error).__name__}: {error}") from error
    print(f"{len(seeds)} runs, {total} messages")


def test_a_seed_gives_the_same_history_every_time():
    """Python orders sets differently in every process, so nothing may depend on that."""
    tests = Path(__file__).parents[1]
    runs = []
    for number in ("1", "2"):
        env = {**os.environ, "PYTHONHASHSEED": number, "PYTHONPATH": str(tests)}
        command = [sys.executable, __file__, "4", "5"]
        done = subprocess.run(command, env=env, capture_output=True, text=True, check=True)
        runs.append(done.stdout)
    assert runs[0] == runs[1]
    assert runs[0].count("best_changed") > 20


def test_scale():
    network = Network(
        relationships([(HUB, NOC), (HUB, EAST), (HUB, WEST)], [(EAST, NOC)]),
    )
    names = [Capability.parse(f"netops.example/n{number}") for number in range(1000)]
    for domain in (EAST, WEST):
        for name in names:
            offer(network[domain], domain, name)
    began = time.process_time()
    network.connect()
    updates = network.settle()
    seconds = time.process_time() - began
    assert all(network[NOC].best_exact(name).via == EAST for name in names)
    assert seconds < 10
    print(f"1000 capabilities, 2 origins, 4 gateways: {updates:,} updates, {seconds:.1f} s CPU")


if __name__ == "__main__":  # the event logs of some seeds, for the test above
    for seed in map(int, sys.argv[1:]):
        for domain, core in history(seed)[0].cores.items():
            for event in core.log.events:
                print(json.dumps({"domain": domain, **event}, default=str))
