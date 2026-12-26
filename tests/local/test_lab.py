"""The five domains as processes: up, broken, healed, down (Sections 4.5, 4.10 and 4.15)."""

import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest
from labs import own_lab
from sessions import EAST, HUB, NOC, WEST
from typer.testing import CliRunner

from abr import LabNotReady, jsonl
from abr.cli import app
from abr.lab import gen

ROLES = {
    "dns",
    *("agent-east", "agent-west", "agent-hub", "agent-rogue"),
    *("gw-noc", "gw-east", "gw-west", "gw-hub", "gw-rogue"),
}
APPLY, DIAG = "netops.example/change.apply", "netops.example/diag.path"
ROUTES = {  # the table in Section 4.5
    APPLY: [EAST],
    DIAG: [HUB],
    "secops.example/ioc.lookup": [HUB],
    "secops.example/host.isolate": [HUB, WEST],
}


@pytest.fixture(scope="module")
def lab(tmp_path_factory):
    with own_lab(tmp_path_factory.mktemp("lab")) as lab:
        yield lab


@pytest.fixture
def healthy(lab):
    lab.up()
    return lab


def soon(condition, limit=5.0):
    end = time.monotonic() + limit
    while not condition():
        assert time.monotonic() < end
        time.sleep(0.02)


def best_at_noc(lab):
    routes = lab.admin(NOC, "GET", "/routes")["routes"]
    return {one["capability"]: one["path"][::-1] for one in routes if one["best"]}


def sessions(lab):
    """The state of all session ends."""
    return {
        (domain, one["domain"]): one["state"]
        for domain in lab.lab.domains
        for one in lab.admin(domain, "GET", "/summary")["neighbors"]
    }


def test_up(lab):
    assert set(lab.states()) == ROLES
    assert set(lab.states().values()) == {"stopped"}
    assert len(lab.missing()) == 10
    seconds = lab.up()
    assert 0 < seconds < 15
    print(f"healthy after {seconds:.1f} s")
    assert set(lab.states().values()) == {"running"}
    assert list(sessions(lab).values()) == ["established"] * 12
    assert best_at_noc(lab) == ROUTES
    assert lab.missing() == []
    assert all(os.getsid(pid) == pid for pid in lab.processes())  # they outlive our terminal


def test_up_after_one_that_was_interrupted(healthy):
    """Some roles run, and one of the gateways does not answer yet."""
    lab = healthy
    lab.down()
    lab.start("dns")
    where = str(lab.lab.dns.loopback), lab.lab.dns.loopback_port
    socket.create_connection(where, 1).close()  # it answers as soon as start() is done
    lab.start("agent-east")
    lab.start("gw-noc")
    lab.up()
    assert lab.missing() == []


def test_up_with_another_file(healthy):
    """The processes that run were made from the old one."""
    text = healthy.file.read_text()
    healthy.file.write_text(text + "# a comment\n")
    with pytest.raises(ValueError, match="has changed since the lab was made"):
        healthy.up()
    healthy.file.write_text(text)


def test_up_twice(healthy):
    before = healthy.processes().keys()
    healthy.up()
    assert healthy.processes().keys() == before


@pytest.mark.parametrize(
    ("fault", "role", "state"),
    [
        ("F1", "agent-east", "stopped"),
        ("F2", "agent-east", "frozen"),
        ("F3", "gw-east", "stopped"),
        ("F4", "gw-east", "frozen"),
        ("F7", "agent-hub", "stopped"),
    ],
)
def test_a_role_that_is_killed_or_frozen(healthy, fault, role, state):
    before = time.time()
    t0 = healthy.fault(fault)
    assert before <= t0 <= time.time() < before + 0.5
    assert healthy.states()[role] == state
    assert {one for one, now in healthy.states().items() if now != "running"} == {role}
    assert healthy.missing() == [f"{role} is {state}"]
    healthy.heal()
    assert healthy.missing() == []


def test_what_a_role_uses(healthy):
    (before, memory), start = healthy.usage("gw-hub"), time.monotonic()
    assert 20 * 2**20 < memory < 300 * 2**20
    while healthy.usage("gw-hub")[0] == before:  # keepalives and probes need a little
        assert time.monotonic() - start < 10
        time.sleep(0.05)
    assert healthy.usage("gw-hub")[0] - before < time.monotonic() - start
    with pytest.raises(ValueError):
        healthy.usage("gw-nobody")


def test_drain_and_then_stop(healthy):
    """The agent works for two more seconds, and nobody sends it anything new by then."""
    before = time.time()
    t0 = healthy.fault("F6")
    assert before <= t0 < before + 0.5
    assert time.time() - t0 >= 2
    assert healthy.states()["agent-east"] == "stopped"
    [drained] = [one for one in healthy.read("gw-east", "events") if one["ev"] == "drain"]
    assert (drained["capabilities"], drained["t"] - t0 < 0.5) == ([APPLY], True)
    assert best_at_noc(healthy)[APPLY] == [HUB, WEST]
    healthy.heal()
    assert best_at_noc(healthy) == ROUTES


def test_another_path_to_the_same_agent(healthy):
    healthy.fault("F8")
    soon(lambda: best_at_noc(healthy).get(APPLY) == [HUB, EAST])
    ends = sessions(healthy)
    assert {ends.pop((NOC, EAST)), ends.pop((EAST, NOC))} == {"idle"}
    assert set(ends.values()) == {"established"}
    missing = healthy.missing()
    assert "the session of noc.example with east.example is idle" in missing
    assert f"gw-noc reaches {APPLY} over hub.example east.example" in missing
    healthy.heal()
    assert best_at_noc(healthy) == ROUTES


def test_a_fault_this_lab_cannot_have(healthy):
    with pytest.raises(ValueError, match="F5"):
        healthy.fault("F5")


def test_heal_after_everything_at_once(healthy):
    for fault in ("F8", "F2", "F4", "F7"):
        healthy.fault(fault)
    healthy.signal("dns", signal.SIGKILL)
    healthy.heal()
    assert healthy.missing() == []
    assert set(sessions(healthy).values()) == {"established"}


def test_all_records_in_their_order(healthy, tmp_path):
    healthy.collect(tmp_path, 0)
    events = list(jsonl.read(tmp_path / "events.jsonl"))
    times = [one["t"] for one in events]
    assert times == sorted(times)
    assert {one["domain"] for one in events if one["ev"] == "started"} == set(healthy.lab.domains)


def test_the_records_of_a_time(healthy, tmp_path):
    healthy.fault("F8")
    healthy.heal()
    start = time.time()
    healthy.fault("F8")
    healthy.heal()  # and by now both ends have written down what happened
    healthy.collect(tmp_path, start)
    events = list(jsonl.read(tmp_path / "events.jsonl"))
    downs = {(one["domain"], one["neighbor"]) for one in events if one["ev"] == "session_down"}
    assert downs == {(NOC, EAST), (EAST, NOC)}
    assert all(one["t"] >= start for one in events)
    assert (tmp_path / "executions.jsonl").read_text() == ""


def test_a_request_through_this_lab(healthy, tmp_path):
    start = time.time()
    command = healthy.noc("send", APPLY, "add a VLAN")
    done = subprocess.run(command, capture_output=True, text=True, timeout=20)
    assert (done.returncode, done.stderr) == (0, "")
    assert "done by agent-east" in done.stdout
    healthy.collect(tmp_path, start)
    [executed] = jsonl.read(tmp_path / "executions.jsonl")
    assert (executed["agent"], executed["capability"]) == ("agent-east", APPLY)


def test_down_ends_a_frozen_role_too(healthy):
    healthy.fault("F2")
    healthy.fault("F4")
    twice = subprocess.Popen(healthy.commands["agent-east"], stderr=subprocess.DEVNULL)
    pids = [*healthy.processes()]
    assert len(pids) == 11
    before = time.monotonic()
    healthy.down()
    assert time.monotonic() - before < 3  # nobody had to be killed
    twice.wait()
    assert healthy.processes() == {}
    assert not any(alive(pid) for pid in pids)
    healthy.down()
    healthy.up()


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_only_what_belongs_to_this_lab_is_stopped(healthy):
    """Another program whose command line only looks similar."""
    config = healthy.commands["gw-noc"][-1]
    similar = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)", "gateway", "--config", config]
    )
    try:
        healthy.down()
        assert similar.poll() is None
    finally:
        similar.kill()
        similar.wait()


def test_a_role_that_cannot_start(lab):
    """Somebody else has its port. The error names the role and says why it gave up."""
    lab.down()
    address = f"127.{lab.lab.domains[EAST].loopback}.1.10"
    with socket.create_server((address, 9443)):
        before = time.monotonic()
        with pytest.raises(LabNotReady, match=r"agent-east is stopped: .*Address already in use"):
            lab.up()
        assert time.monotonic() - before < 10
    lab.up()
    assert lab.missing() == []
    log = Path(lab.commands["agent-east"][-1]).with_suffix(".log")
    assert "Address already in use" in log.read_text()  # still there, for whoever looks later


def test_the_commands(lab, monkeypatch):
    monkeypatch.setattr(gen, "RUN", lab.run)
    monkeypatch.setattr(gen, "FILE", lab.run.parent / "lab.yaml")

    def abr(*argv):
        done = CliRunner().invoke(app, ["lab", *argv])
        return done.exit_code, done.stdout, done.stderr

    lab.down()
    code, out, err = abr("status")
    assert (code, err) == (2, "")
    assert out.splitlines()[0].split() == ["Role", "State"]
    assert out.count("stopped") == 10
    code, out, _ = abr("up")
    assert (code, out.partition(" after ")[0]) == (0, "healthy")
    code, out, _ = abr("status")
    assert (code, out.count("running"), out.splitlines()[-1]) == (0, 10, "healthy")
    code, _, err = abr("gen")
    assert (code, err) == (1, "error: the lab is running, stop it first: abr lab down\n")
    assert abr("fault", "F1")[0] == 0
    code, out, _ = abr("status")
    assert (code, out.count("running"), out.count("stopped")) == (2, 9, 1)
    code, _, err = abr("fault", "F5")
    assert (code, err.count("\n")) == (1, 1)
    code, out, _ = abr("heal")
    assert (code, out.partition(" after ")[0]) == (0, "healthy")
    assert abr("down") == (0, "", "")
    assert lab.processes() == {}
    code, _, err = abr("fault", "F1")
    assert (code, err) == (2, "error: agent-east is stopped\n")
