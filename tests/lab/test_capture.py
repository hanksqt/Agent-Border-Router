"""What passes the router in front of gw-noc, in a file that can be read (Section 4.12)."""

import subprocess

import pytest
from typer.testing import CliRunner

from abr.checks.common import PROBLEMS, tshark
from abr.cli import app

NOC, EAST, HUB, ROGUE = "noc.example", "east.example", "hub.example", "rogue.example"
WAN = {NOC: "203.0.113.2", EAST: "203.0.113.6", HUB: "203.0.113.14", ROGUE: "203.0.113.18"}
APPLY = "netops.example/change.apply"


def states(lab):
    return {one["domain"]: one["state"] for one in lab.admin(NOC, "GET", "/summary")["neighbors"]}


@pytest.fixture(scope="module")
def capture(lab, tmp_path_factory):
    """One request in it. Before that, the operator had shut the session with rogue.

    All roles are new, because a connection that is older than the recording stays encrypted.
    """
    file = tmp_path_factory.mktemp("capture") / "lab.pcapng"
    lab.stop()
    lab.up()
    lab.admin(NOC, "POST", "/neighbor", domain=ROGUE, action="shut")
    with lab.capture(file):
        assert states(lab) == {EAST: "established", HUB: "established", ROGUE: "idle"}
        assert lab.missing() == [
            "the session of noc.example with rogue.example is idle",
            "the session of rogue.example with noc.example is idle",
        ]
        sent = subprocess.run(lab.noc("send", APPLY, "for the capture"), capture_output=True)
        assert sent.returncode == 0, sent
    assert states(lab)[ROGUE] == "idle"
    lab.up()
    return file


@pytest.fixture
def recorders(inside):
    """The IDs of all that run on inet. PID 1 of a container never removes a zombie."""
    return lambda: inside("inet", "pgrep", "--runstates", "DRS", "tcpdump")[1].split()


def rows(file, only, *names):
    chosen = [option for name in names for option in ("-e", name)]
    lines = tshark(file, "-Y", only, "-T", "fields", *chosen).splitlines()
    return [line.split("\t") for line in lines]


def test_a_session_from_its_first_message(capture):
    between = f"ip.addr == {WAN[NOC]} && ip.addr == {WAN[EAST]}"
    messages = rows(capture, f"abrp && {between}", "ip.src", "_ws.col.info")
    said = {
        domain: [info for source, info in messages if source == WAN[domain]]
        for domain in (EAST, NOC)
    }
    assert said[EAST][:4] == [
        "OPEN east.example, peer, hold time 3 s",
        "KEEPALIVE",
        "UPDATE netops.example/change.apply path [east.example]",
        "UPDATE End-of-RIB",
    ]
    assert said[NOC][:3] == [
        "OPEN noc.example, peer, hold time 3 s",
        "KEEPALIVE",
        "UPDATE End-of-RIB",
    ]


def test_every_route_of_the_transit(capture):
    routes = rows(capture, f"abrp.update.capability && ip.src == {WAN[HUB]}", "_ws.col.info")
    assert sorted(info for (info,) in routes) == [
        "UPDATE netops.example/change.apply path [hub.example east.example]",
        "UPDATE netops.example/diag.path path [hub.example]",
        "UPDATE secops.example/host.isolate path [hub.example west.example]",
        "UPDATE secops.example/ioc.lookup path [hub.example]",
    ]


def test_a_request_in_clear_text(capture):
    requests = rows(capture, "http.request.method == POST", "http.request.uri", "ip.dst")
    assert requests == [[f"/fwd/{APPLY}", WAN[EAST]]]
    assert "for the capture" in tshark(capture, "-Y", "http.request.method == POST", "-V")


def test_nothing_is_malformed(capture):
    assert rows(capture, PROBLEMS, "frame.number") == []


def test_nobody_records_any_more(capture, recorders):
    assert recorders() == []


def test_the_recorder_ends_with_whoever_wanted_it(healthy, tmp_path, recorders):
    with pytest.raises(KeyboardInterrupt), healthy.capture(tmp_path / "x.pcapng"):
        assert len(recorders()) == 1
        raise KeyboardInterrupt
    assert recorders() == []
    assert list(tmp_path.iterdir()) == []


def test_the_new_sessions_are_there_before_it_goes_on(healthy, tmp_path, inside):
    """Also on a slow line, where a session needs almost a second to begin."""
    slow = ["tc", "qdisc", "add", "dev", "eth1", "root", "netem", "delay", "200ms"]
    assert inside("inet", *slow)[0] == 0
    with healthy.capture(tmp_path / "x.pcapng"):
        assert set(states(healthy).values()) == {"established"}


def test_the_command(healthy, tmp_path):
    file = tmp_path / "x.pcapng"
    done = CliRunner().invoke(app, ["lab", "capture", "--seconds", "2", "--out", str(file)])
    assert (done.exit_code, done.stdout, done.stderr) == (0, f"recording for 2 s\n{file}\n", "")
    times = [float(at) for (at,) in rows(file, "abrp", "frame.time_relative")]
    assert 2 < max(times) < 6
    assert healthy.missing() == []
