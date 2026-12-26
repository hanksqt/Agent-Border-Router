"""What a fault does to the network, and that nothing of it stays (Section 4.15)."""

import json
import os
import re
import signal
import subprocess
import sys
import time

import pytest

NOC, EAST, WEST, HUB = "noc.example", "east.example", "west.example", "hub.example"
WAN = {NOC: "203.0.113.2", EAST: "203.0.113.6", WEST: "203.0.113.10", HUB: "203.0.113.14"}
DNS = "203.0.113.22"
APPLY = "netops.example/change.apply"


@pytest.fixture
def ping(inside):
    """Packets lost in percent, and the median of the round trips in ms."""

    def ping(domain, to, count=5):
        short = domain.partition(".")[0]
        _, output = inside(f"gw-{short}", "ping", "-c", f"{count}", "-i", "0.002", "-W", "1", to)
        times = sorted(float(ms) for ms in re.findall(r"time=([\d.]+) ms", output))
        return 100 - 100 * len(times) / count, times[len(times) // 2] if times else None

    return ping


def soon(condition, limit=5.0):
    end = time.monotonic() + limit
    while not condition():
        assert time.monotonic() < end
        time.sleep(0.05)


def path_at_noc(lab):
    routes = lab.admin(NOC, "GET", "/routes")["routes"]
    return next(one["path"][::-1] for one in routes if one["best"] and one["capability"] == APPLY)


def test_a_healthy_network(healthy, ping):
    for one, to in [(NOC, WAN[EAST]), (EAST, WAN[NOC]), (NOC, WAN[HUB]), (WEST, DNS)]:
        lost, ms = ping(one, to)
        assert lost == 0
        assert ms < 2


def test_a_link_that_is_cut(healthy, ping):
    """Only between these two, in both directions. The other sessions of both go on."""
    healthy.fault("F5")
    assert ping(NOC, WAN[EAST])[0] == ping(EAST, WAN[NOC])[0] == 100
    assert ping(NOC, WAN[HUB])[0] == ping(EAST, WAN[HUB])[0] == ping(NOC, DNS)[0] == 0
    soon(lambda: path_at_noc(healthy) == [HUB, EAST])
    missing = healthy.missing()
    for direction in (f"from {WAN[NOC]} to {WAN[EAST]}", f"from {WAN[EAST]} to {WAN[NOC]}"):
        assert sum(direction in one and "blackhole" in one for one in missing) == 1
    assert [one for one in missing if "session" in one and HUB in one] == []
    healthy.heal()
    assert ping(NOC, WAN[EAST])[0] == 0


def test_nobody_is_told_that_a_link_is_cut(healthy):
    """Only the timers notice it. A refused connection would be known at once."""
    before = time.time()
    t0 = healthy.fault("F8")
    assert before <= t0 < before + 0.1
    ends = (NOC, EAST), (EAST, NOC)

    def why():
        """How each end of the session explains its end."""
        return [
            one["why"]
            for domain, other in ends
            for one in healthy.read(f"gw-{domain.partition('.')[0]}", "events")
            if one["t"] > t0 and one["ev"] == "session_down" and one["neighbor"] == other
        ]

    soon(lambda: len(why()) == 2)
    assert all("hold" in one for one in why()), why()


def test_a_long_distance(healthy, ping):
    """10 ms per direction between gateways. No session ends, and DNS is on its own port."""
    healthy.fault("N1")
    for one, to in [(NOC, WAN[EAST]), (WEST, WAN[HUB])]:
        lost, ms = ping(one, to)
        assert lost == 0
        assert 20 <= ms < 25
    assert 10 <= ping(NOC, DNS)[1] < 15
    time.sleep(4)  # longer than the hold time
    faults = healthy.missing()
    assert len(faults) == 5
    assert all(one.startswith("inet still has a fault: qdisc netem") for one in faults)
    healthy.up()  # not only heal
    assert healthy.missing() == []
    assert ping(NOC, WAN[EAST])[1] < 2


def test_one_way_loss(healthy, ping, inside):
    """Nothing reaches gw-east, but what it sends still arrives."""

    def echoes():
        """Pings that gw-noc has received so far."""
        names, values = re.findall(
            r"^Icmp: (.+)$", inside("gw-noc", "cat", "/proc/net/snmp")[1], re.M
        )
        return int(dict(zip(names.split(), values.split(), strict=True))["InEchos"])

    healthy.fault("N2")
    before = echoes()
    assert ping(EAST, WAN[NOC])[0] == 100
    assert echoes() == before + 5
    assert ping(HUB, WAN[EAST])[0] == 100
    assert ping(NOC, WAN[HUB])[0] == 0
    soon(lambda: path_at_noc(healthy) == [HUB, WEST])


def test_a_bad_line(healthy, ping):
    """20 percent on each of two ports: a round trip between them needs both, 64 of 100 survive.

    With 1000 pings the result is between 28 and 44 percent, unless something is wrong.
    """
    healthy.fault("N3")
    assert 28 < ping(NOC, WAN[EAST], 1000)[0] < 44
    assert 12 < ping(NOC, WAN[HUB], 1000)[0] < 28  # only one of the two ports
    assert ping(HUB, WAN[WEST], 100)[0] == 0


def test_heal_after_several_at_once(healthy, ping):
    for fault in ("F5", "N1", "F2", "F3"):
        healthy.fault(fault)
    healthy.heal()
    assert healthy.missing() == []
    lost, ms = ping(NOC, WAN[EAST])
    assert (lost, ms < 2) == (0, True)


def test_somebody_presses_ctrl_c(healthy, inside):
    """The delay stays until the next up. The load ends with the next measurement."""

    def loads():
        return inside("noc-ops", "pgrep", "--full", "abr noc load")[1].split()

    command = [sys.executable, "-P", "-m", "abr", "lab", "scenario", "N1", "--backend", "clab"]
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as run:
        soon(lambda: any("netem" in one for one in healthy.missing()), 20)
        run.send_signal(signal.SIGINT)
        run.communicate(timeout=20)
    assert run.returncode != 0
    healthy.stop()
    assert loads() == []
    healthy.up()
    assert healthy.missing() == []


def test_a_run_in_the_containers(healthy, tmp_path):
    """A short one, for the four files and what is in them."""
    from abr.lab.scenarios import Runner, Scenario, verdict

    one = Scenario(
        title="x", fault="F5", seconds=5, path="hub east", drops=[(NOC, EAST)], show=["path"]
    )
    [record] = Runner(healthy, tmp_path).run("X1", one, 0.5, 1)
    passed, text = verdict(record)
    assert (passed, text) == (True, "path is hub east")
    [folder] = tmp_path.iterdir()
    assert folder.name.endswith("-clab-X1-1")
    assert {file.name for file in folder.iterdir() if file.stat().st_size} == {
        "run.json",
        "requests.jsonl",
        "events.jsonl",
        "executions.jsonl",
    }
    assert {file.stat().st_uid for file in folder.iterdir()} == {os.getuid()}
    saved = json.loads((folder / "run.json").read_text())
    assert (saved["backend"], saved["show"]) == ("clab", ["path"])
    assert saved["metrics"]["lost"] == 1
