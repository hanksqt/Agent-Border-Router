"""The core as a whole: the lab of Section 4.5, and the life of a route (Section 3.16)."""

from dataclasses import replace

import pytest
from network import EAST, HUB, KEYS, LAB, NOC, WEST, Network, make_core, offer, relationships
from vectors import AT_HUB, ORIGIN

from abr.core.checks import Mode, Policy
from abr.core.reasons import Reason
from abr.crypto.keys import KeyStore
from abr.names import Capability
from abr.wire.messages import Hop, Role, Route, Update

APPLY = Capability.parse("netops.example/change.apply")
CUSTOMER, PEER, PROVIDER = Role.PROVIDER, Role.PEER, Role.CUSTOMER  # what they are to us

OFFERS = [
    ("netops.example/change.apply", False, 1, [EAST, WEST]),
    ("netops.example/diag.path", True, 0, [WEST, HUB]),
    ("secops.example/ioc.lookup", True, 0, [HUB]),
    ("secops.example/host.isolate", False, 0, [WEST]),
]


def lab():
    network = Network(LAB)
    for name, safe, max_extra, domains in OFFERS:
        for domain in domains:
            offer(network[domain], domain, name, safe=safe, max_extra=max_extra)
    network.connect()
    network.settle()
    return network


def paths_at(network, domain):
    """The best path for every name, nearest domain first, as in the table of Section 4.5."""
    paths = {}
    for name, *_ in OFFERS:
        best = network[domain].best_exact(Capability.parse(name))
        path = [hop.removesuffix(".example") for hop in reversed(best.path)] if best else []
        paths[name.partition("/")[2]] = " ".join(path)
    return paths


HEALTHY = {
    "change.apply": "east",
    "diag.path": "hub",
    "ioc.lookup": "hub",
    "host.isolate": "hub west",
}


def test_noc_has_the_expected_routes():
    network = lab()
    assert paths_at(network, NOC) == HEALTHY
    assert [core.log.of("route_refused") for core in network.cores.values()] == [[]] * 5


def test_when_agent_east_dies_noc_goes_to_west_and_back():
    network = lab()
    network[EAST].local_down(APPLY)
    network.settle()
    assert paths_at(network, NOC) == {**HEALTHY, "change.apply": "hub west"}
    offer(network[EAST], EAST, APPLY, max_extra=1)
    network.settle()
    assert paths_at(network, NOC) == HEALTHY


def test_when_the_link_to_east_is_cut_noc_goes_over_hub_and_back():
    network = lab()
    network.cut(EAST, NOC)
    network.settle()
    assert paths_at(network, NOC) == {**HEALTHY, "change.apply": "hub east"}
    network.connect((EAST, NOC))
    network.settle()
    assert paths_at(network, NOC) == HEALTHY


# Refresh and expiry


@pytest.mark.parametrize(("lifetime", "third"), [(60, 20), (30, 10)])
def test_our_own_route_gets_a_new_time_after_a_third_of_its_life(lifetime, third):
    core = make_core(NOC, {EAST: CUSTOMER}, lifetime=lifetime)
    offer(core, NOC, APPLY)
    first = core.best_exact(APPLY).route.origin.issued
    core.clock.advance(third - 0.1)
    core.tick()
    assert core.best_exact(APPLY).route.origin.issued == first
    core.clock.advance(0.1)
    core.tick()
    fresh = core.best_exact(APPLY).route.origin
    assert (fresh.issued, fresh.lifetime) == (first + third * 1000, lifetime)
    assert len(core.log.of("best_changed")) == 1


def test_a_clock_that_was_ahead_and_jumps_back_gives_a_new_time_at_once():
    core = make_core(NOC, {EAST: CUSTOMER})
    offer(core, NOC, APPLY)
    core.clock.wall -= 3600
    core.tick()
    assert core.best_exact(APPLY).route.origin.issued == int(core.clock.wall * 1000)


def test_routes_stay_alive_for_as_long_as_their_origin_refreshes_them():
    network = lab()
    network.tick(200)
    assert paths_at(network, NOC) == HEALTHY
    assert network[NOC].log.of("route_expired") == []


def test_a_new_card_is_announced_at_once():
    network = lab()
    network[EAST].local_up(APPLY, network[EAST].best_exact(APPLY).route.grant, False, b"n" * 32)
    network.settle()
    assert network[NOC].best_exact(APPLY).route.origin.card_digest == b"n" * 32


def test_a_route_whose_time_ran_out_is_dropped():
    core = make_core(HUB, {EAST: CUSTOMER, NOC: CUSTOMER})
    core.neighbor_up(EAST)
    core.received(EAST, Update(route=AT_HUB))
    core.clock.advance(60)
    core.tick()
    assert core.best_exact(APPLY).via == EAST
    core.clock.advance(0.001)
    core.tick()
    assert core.best_exact(APPLY) is None
    assert core.log.of("route_expired") == [
        {"ev": "route_expired", "neighbor": EAST, "capability": APPLY}
    ]


def test_hidden_withdrawal():
    """A transit that swallows withdrawals can keep a dead route alive for its lifetime only."""
    network = Network(relationships([(HUB, EAST), (HUB, NOC)]))
    network.swallowed.add((HUB, NOC))
    offer(network[EAST], EAST, APPLY)
    network.connect()
    network.settle()
    network[EAST].local_down(APPLY)
    network.settle()
    assert network[HUB].best_exact(APPLY) is None
    seconds = 0
    while network[NOC].best_exact(APPLY):
        network.tick()
        seconds += 1
        assert seconds <= 62
    assert seconds > 59
    print(f"route gone after {seconds} s")


# Blocks


def blocked():
    core = make_core(NOC, {EAST: PEER, HUB: PROVIDER, WEST: CUSTOMER}, mode=Mode.OFF)
    for domain, direction in ((EAST, 1), (HUB, 2)):
        core.neighbor_up(domain)
        route = Route(APPLY, ORIGIN, (Hop(domain, direction, bytes(8), bytes(64)),), b"")
        core.received(domain, Update(route=route))
    assert core.best_exact(APPLY).via == EAST
    core.block(EAST, 5)
    return core


def test_a_blocked_neighbor_is_out_of_the_choice_for_its_time():
    core = blocked()
    assert core.best_exact(APPLY).via == HUB
    assert core.best_to(APPLY, EAST) is None
    core.clock.advance(4.9)
    core.tick()
    assert core.best_exact(APPLY).via == HUB
    core.clock.advance(0.1)
    core.tick()
    assert core.best_exact(APPLY).via == EAST


def test_a_block_does_not_care_about_the_wall_clock():
    core = blocked()
    core.clock.wall += 30
    core.tick()
    assert core.best_exact(APPLY).via == HUB


def test_a_block_outlives_the_session():
    core = blocked()
    core.neighbor_down(EAST)
    core.neighbor_up(EAST)
    core.received(EAST, Update(route=Route(APPLY, ORIGIN, (Hop(EAST, 1, b"", b""),), b"")))
    assert core.best_exact(APPLY).via == HUB
    core.clock.advance(5)
    core.tick()
    assert core.best_exact(APPLY).via == EAST


def test_a_block_can_end_or_begin_without_a_session():
    core = blocked()
    core.neighbor_down(EAST)
    core.block(WEST, 5)
    core.clock.advance(5)
    core.tick()
    assert core.best_exact(APPLY).via == HUB


# New lists, keys and modes


def hub_with(**settings):
    hub = make_core(HUB, {EAST: CUSTOMER, NOC: CUSTOMER}, **settings)
    hub.neighbor_up(EAST)
    hub.neighbor_up(NOC)
    return hub


def change(core, keys=KEYS, **settings):
    core.config = replace(core.config, **settings)
    core.reconfigure(core.config, keys)


def updates(core, domain):
    return list(iter(lambda: core.next_update(domain), None))


def test_a_new_import_list_judges_the_stored_routes_again():
    hub = hub_with()
    hub.received(EAST, Update(route=AT_HUB))
    change(hub, neighbors={**hub.config.neighbors, EAST: Policy(CUSTOMER)})
    assert hub.best_exact(APPLY) is None
    assert [event["reason"] for event in hub.log.of("route_refused")] == ["policy_denied"]
    change(hub, neighbors={**hub.config.neighbors, EAST: Policy(CUSTOMER, ("*",))})
    assert hub.best_exact(APPLY).via == EAST


def test_the_choice_changes_once_and_only_after_everything_is_judged():
    core = make_core(NOC, {EAST: PEER, HUB: PROVIDER}, mode=Mode.OFF, leak_check=False)
    for domain in (EAST, HUB):
        core.neighbor_up(domain)
        route = Route(APPLY, ORIGIN, (Hop(domain, 0, b"", b""),), b"")
        core.received(domain, Update(route=route))
    before = len(core.log.of("best_changed"))
    change(core, neighbors={EAST: Policy(PEER), HUB: Policy(PROVIDER)})
    assert [event["via"] for event in core.log.of("best_changed")[before:]] == [None]


def test_new_keys_judge_the_stored_routes_again():
    hub = hub_with()
    hub.received(EAST, Update(route=AT_HUB))
    change(hub, keys=KeyStore({}, {}))
    assert hub.best_exact(APPLY) is None
    change(hub)
    assert hub.best_exact(APPLY).via == EAST


def test_a_new_mode_judges_the_stored_routes_again():
    hub = hub_with(mode=Mode.OFF)
    hub.received(EAST, Update(route=replace(AT_HUB, grant=b"no grant")))
    assert hub.best_exact(APPLY).via == EAST
    change(hub, mode=Mode.PATH)
    assert hub.best_exact(APPLY) is None


def test_a_new_export_list_reaches_the_neighbors():
    hub = hub_with()
    hub.received(EAST, Update(route=AT_HUB))
    assert len(updates(hub, NOC)) == 2
    called = []
    hub.on_change = called.append
    neighbors = hub.config.neighbors
    change(hub, neighbors={**neighbors, NOC: Policy(CUSTOMER, ("*",))})
    assert called == [EAST, NOC]
    assert updates(hub, NOC) == [Update(withdrawn=(APPLY,))]
    change(hub, neighbors=neighbors)
    [update] = updates(hub, NOC)
    assert update.route.capability == APPLY


# What the operator sees


def seen(network, domain):
    """Each stored route: its name without the namespace, and what is said about it."""
    return [
        (
            route.route.capability.name,
            route.via.partition(".")[0],
            [hop.domain.partition(".")[0] for hop in route.route.path],
            route.preference,
            route.best,
        )
        for route in network[domain].candidates()
    ]


def test_every_stored_route_the_best_of_each_name_first():
    network = lab()
    assert seen(network, NOC) == [
        ("change.apply", "east", ["east"], 200, True),
        ("change.apply", "hub", ["east", "hub"], 100, False),
        ("diag.path", "hub", ["hub"], 100, True),
        ("host.isolate", "hub", ["west", "hub"], 100, True),
        ("ioc.lookup", "hub", ["hub"], 100, True),
    ]
    assert seen(network, EAST)[0] == ("change.apply", "east", [], 1000, True)
    assert not any(route.blocked or route.refused for route in network[NOC].candidates())


def test_what_is_wrong_with_a_route_is_shown_too():
    network = lab()
    policy = Policy(Role.CUSTOMER, imports=("netops.example/",), exports=("*",), prefer=7)
    neighbors = network[NOC].config.neighbors | {HUB: policy}
    network[NOC].reconfigure(replace(network[NOC].config, neighbors=neighbors), KEYS)
    network[NOC].block(EAST, 5)
    shown = {(str(c.route.capability), c.via): c for c in network[NOC].candidates()}
    apply = [c for (name, _), c in shown.items() if name.endswith("change.apply")]
    assert [(c.via, c.best, c.blocked, c.preference) for c in apply] == [
        (HUB, True, False, 107),
        (EAST, False, True, 200),
    ]
    lookup = shown["secops.example/ioc.lookup", HUB]
    assert (lookup.refused, lookup.best) == ((Reason.POLICY_DENIED, ""), False)


def test_the_order_is_best_then_usable_by_rank_then_refused():
    paths = {  # each neighbor, what it is to us, and the domains before it
        "refused": (CUSTOMER, [NOC]),  # a loop
        "blocked": (CUSTOMER, []),
        "far": (PEER, ["x.example"]),
        "provider": (PROVIDER, []),
        "z": (PEER, []),
        "y": (PEER, []),
        "best": (PEER, []),
    }
    relations = {f"{name}.example": role for name, (role, _) in paths.items()}
    core = make_core(NOC, relations, mode=Mode.OFF, leak_check=False)
    for name, (_, before) in paths.items():
        core.neighbor_up(f"{name}.example")
        hops = tuple(Hop(domain, 0, b"", b"") for domain in [*before, f"{name}.example"])
        core.received(f"{name}.example", Update(route=Route(APPLY, ORIGIN, hops, b"")))
    core.block("blocked.example", 5)
    shown = [one.via.removesuffix(".example") for one in core.candidates()]
    assert shown == ["best", "blocked", "y", "z", "far", "provider", "refused"]
