"""Whole runs against a real lab, only shorter than the real ones (Sections 4.13 and 7.6)."""

import json
import socket
import time
from collections import Counter
from pathlib import Path
from signal import Signals

import pytest
from labs import own_lab
from typer.testing import CliRunner

from abr import LabNotReady, jsonl
from abr.cli import app
from abr.lab import backend, gen, scenarios
from abr.lab.scenarios import Runner, Scenario, verdict
from abr.names import Capability

NOC, EAST, HUB = "noc.example", "east.example", "hub.example"
EAST_ENDS = ((NOC, EAST), (HUB, EAST))
ALL = (
    *EAST_ENDS,
    (NOC, HUB),
    (HUB, "west.example"),
    (NOC, "rogue.example"),
    (HUB, "rogue.example"),
)
SOMEDAY = 5  # seconds. How fast it is, that is what the real runs are for


@pytest.fixture(scope="module")
def lab(tmp_path_factory):
    with own_lab(tmp_path_factory.mktemp("lab")) as lab:
        lab.up()
        yield lab


@pytest.fixture(autouse=True)
def short(monkeypatch):
    monkeypatch.setattr(scenarios, "FAULT_AFTER", 1.0)


def scenario(fault, seconds=2, **more):
    return Scenario(title="A test", fault=fault, seconds=seconds, **more)


def run(lab, folder, one, lateness=0.5):
    [record] = Runner(lab, folder / "runs").run("X1", one, lateness, 3)
    return record


def lines(folder, name):
    [file] = folder.glob(f"runs/*/{name}.jsonl")
    return list(jsonl.read(file))


def test_a_run_and_its_four_files(lab, tmp_path):
    one = scenario("F1", path="hub west", at_most={"reroute": SOMEDAY, "twice": 0, "late": 0})
    record = run(lab, tmp_path, one)
    assert verdict(record)[0], verdict(record)
    [folder] = (tmp_path / "runs").iterdir()
    assert folder.name.endswith("Z-local-X1-3")
    assert record["run"] == folder.name
    names = {"run.json", "requests.jsonl", "events.jsonl", "executions.jsonl"}
    assert {file.name for file in folder.iterdir()} == names
    assert json.loads((folder / "run.json").read_text()) == json.loads(json.dumps(record))

    requests = lines(tmp_path, "requests")
    assert record["metrics"]["requests"] == len(requests) == 40
    assert record["metrics"]["by"].keys() == {"agent-east", "agent-west"}
    first = min(line["planned"] for line in requests)
    assert 1 <= record["t0"] - first < 1.5
    assert max(line["sent"] for line in requests) < record["healed"]
    assert record["start"] < first

    done = {line["message"] for line in lines(tmp_path, "executions")}
    assert {line["message"] for line in requests if not line["error"]} <= done
    assert all(line["t"] >= record["start"] for line in lines(tmp_path, "events"))
    assert record["parameters"] == {
        "title": "A test",
        "fault": "F1",
        "capability": "netops.example/change.apply",
        "safe": False,
        "rate": 20,
        "seconds": 2,
        "work": 0.02,
        "pause": None,
        "ask": False,
        "straight": False,
        "fault_first": False,
        "heal_after": None,
        "watch": None,
        "switches": {},
        "shut": [],
        "drops": [],
    }
    assert len(record["commit"].removesuffix("-dirty")) == 40
    assert record["machine"].keys() == {"cpu", "cpus", "memory_gib", "kernel", "python"}
    assert socket.gethostname() not in (folder / "run.json").read_text()
    assert lab.missing() == []


def test_what_an_agent_does_during_the_healing_counts_too(lab, tmp_path, monkeypatch):
    """A frozen one does what it had received only when it goes on."""
    file = Path(lab.commands["agent-east"][-1]).with_name("executions.jsonl")
    heal, before = lab.heal, len(list(jsonl.read(file)))

    def and_one_message_again():
        if done := list(jsonl.read(file))[before:]:
            jsonl.write(file, [done[0] | {"t": time.time()}])
        return heal()

    monkeypatch.setattr(lab, "heal", and_one_message_again)
    record = run(lab, tmp_path, scenario("F8", drops=EAST_ENDS[:1], at_most={"twice": 0}))
    assert verdict(record) == (False, "twice is 1, the limit is 0")


def test_second_messages(lab, tmp_path):
    one = scenario("F8", pause=0.5, path="hub east", drops=EAST_ENDS[:1])
    record = run(lab, tmp_path, one)
    assert verdict(record)[0], verdict(record)
    assert record["metrics"]["requests"] == 80
    assert record["metrics"]["followed"].keys() == {"agent-east"}
    assert record["metrics"]["moved"] == 0


def to_east(**more):
    """The switches of a baseline. hub only passes on what is for somebody else."""
    fixed = {"next_hop_source": "static", "providers": [EAST]}
    return {NOC: fixed | more, HUB: fixed}


def test_a_fixed_partner(lab, tmp_path):
    """B1: all is well without a single session, until the partner dies."""
    limits = {"at_most": {"recovered": 0}, "at_least": {"failed": 10}}
    record = run(lab, tmp_path, scenario("F1", shut=ALL, switches=to_east(), **limits))
    assert verdict(record)[0], verdict(record)
    assert record["metrics"]["by"].keys() == {"agent-east"}
    assert record["metrics"]["errors"].keys() <= {"NO_ROUTE", "OUTCOME_UNKNOWN"}
    assert lab.missing() == []


def test_a_directory_that_somebody_corrects(lab, tmp_path):
    """B2: the entry is read again after 1.5 and after 3 s, and it is wrong from 1 to 2 s on."""
    directory = {"next_hop_source": "directory", "directory_ttl": 1.5}
    switches = to_east(**directory, providers=[EAST, "west.example"])
    limits = {"at_most": {"reroute": SOMEDAY}, "at_least": {"failed": 20, "by.agent-west": 5}}
    record = run(lab, tmp_path, scenario("B2", 4, shut=ALL, switches=switches, **limits))
    assert verdict(record)[0], verdict(record)
    assert record["metrics"]["reroute"] > 1.5


def test_a_run_that_is_healed_in_the_middle(lab, tmp_path):
    """D2, and the client needs 15 s until it may ask."""
    limits = {"at_most": {"unsettled": 0, "twice": 0}, "at_least": {"settled": 1}}
    one = scenario("F3", 3, work=0.3, heal_after=0.5, ask=True, drops=EAST_ENDS, **limits)
    record = run(lab, tmp_path, one)
    assert verdict(record)[0], verdict(record)
    assert 0.5 <= record["healed"] - record["t0"] < 1
    done = Counter(line["message"] for line in lines(tmp_path, "executions"))
    asked = [line for line in lines(tmp_path, "requests") if "settled" in line]
    told = {(line["settled"], done[line["message"]]) for line in asked}
    assert ("TASK_STATE_COMPLETED", 1) in told
    assert told <= {("TASK_STATE_COMPLETED", 1), ("never done", 0)}  # that one died with gw-east
    started = [one["domain"] for one in lines(tmp_path, "events") if one["ev"] == "started"]
    assert started == [EAST]


def test_nobody_asks_for_anything(lab, tmp_path):
    limits = {"path": "hub west", "at_most": {"control_reroute": SOMEDAY}}
    record = run(lab, tmp_path, scenario("F3", 1, rate=0, drops=EAST_ENDS, **limits))
    assert verdict(record)[0], verdict(record)
    assert (record["metrics"]["requests"], lines(tmp_path, "requests")) == (0, [])
    assert record["healed"] - record["t0"] >= 1


def test_many_names_at_once(lab, tmp_path, monkeypatch):
    """C1, and one gateway is watched."""
    monkeypatch.setattr(scenarios, "CALM", 1.5)
    monkeypatch.setattr(backend, "MANY", 50)
    limits = {"at_most": {"converged": SOMEDAY, "lost": 0}, "at_least": {"learned": 50}}
    record = run(lab, tmp_path, scenario("C1", 4, watch="gw-hub", drops=ALL, **limits))
    assert verdict(record)[0], verdict(record)
    assert record["metrics"]["learned"] == 50
    watched = record["healed"] - record["t0"] - 1.5
    assert record["usage"]["seconds"] == pytest.approx(watched, abs=0.2)
    assert 0 <= record["usage"]["cpu"] < 1
    assert 20 < record["metrics"]["memory"] < 300  # MiB
    assert lab.missing() == []  # and all of them are gone


@pytest.mark.parametrize(
    ("way", "name"),
    [
        ({"straight": True}, None),  # nobody has told the agent what it is called
        ({}, "netops.example/change.apply"),
        ({"shut": EAST_ENDS[:1]}, "netops.example/change.apply"),
    ],
)
def test_the_three_ways_to_one_agent(lab, tmp_path, way, name):
    limits = {"at_most": {"failed": 0}, "at_least": {"by.agent-east": 40}}
    record = run(lab, tmp_path, scenario("none", work=0, **way, **limits))
    assert verdict(record)[0], verdict(record)
    assert 0 < record["metrics"]["median"] <= record["metrics"]["p99"]
    assert {line["capability"] for line in lines(tmp_path, "executions")} == {name}


def test_a_role_that_stops_before_the_fault_of_a_baseline(lab, tmp_path, monkeypatch):
    """The lab is not healthy there anyway, with all these closed sessions."""
    noc = lab.noc

    def broken_meanwhile(*argv):
        lab.kill("agent-west", Signals.SIGKILL)
        return noc(*argv)

    monkeypatch.setattr(lab, "noc", broken_meanwhile)
    monkeypatch.setattr(scenarios, "TRIES", 1)
    record = run(lab, tmp_path, scenario("F1", shut=ALL, switches=to_east()))
    assert record["problems"] == ["before the fault, agent-west is stopped"]


def test_a_run_that_does_not_count_is_repeated(lab, tmp_path):
    """The scenario does not say that this fault ends a session."""
    records = list(Runner(lab, tmp_path / "runs").run("X1", scenario("F8"), 0.5, 1))
    ended = "the session of east.example with noc.example ended"
    assert [one["problems"] for one in records] == [[ended]] * 3
    assert len(list((tmp_path / "runs").glob("*/run.json"))) == 3


def test_runs_that_end_at_once(lab, tmp_path):
    """Two of them can begin in the same second."""
    nothing = Capability.parse("netops.example/nothing")
    one = scenario("F8", capability=nothing, fault_first=True, drops=EAST_ENDS[:1])
    records = list(Runner(lab, tmp_path / "runs").run("X1", one, 0.5, 1))
    assert ["404" in " ".join(one["problems"]) for one in records] == [True] * 3
    assert len(list((tmp_path / "runs").glob("*-local-X1-1/run.json"))) == 3


def test_a_lab_that_is_not_healthy_before_the_fault(lab, tmp_path, monkeypatch):
    noc = lab.noc

    def broken_meanwhile(*argv):
        lab.admin("west.example", "POST", "/drain")
        return noc(*argv)

    monkeypatch.setattr(lab, "noc", broken_meanwhile)
    monkeypatch.setattr(scenarios, "TRIES", 1)
    record = run(lab, tmp_path, scenario("F1"), lateness=-1)
    route, late = record["problems"]
    assert route == "before the fault, gw-noc has no route for secops.example/host.isolate"
    assert late.startswith("40 of 40 messages were not sent on time")


def test_a_load_that_cannot_begin(lab, tmp_path):
    nothing = Capability.parse("netops.example/nothing")
    with pytest.raises(LabNotReady, match="abr noc load failed: error: .*404"):
        run(lab, tmp_path, scenario("F1", capability=nothing))
    assert lab.missing() == []


def test_a_load_that_dies(lab, tmp_path, monkeypatch):
    """The fault kills it."""
    monkeypatch.setattr(scenarios, "TRIES", 1)
    started = []
    popen = scenarios.subprocess.Popen

    def note(*argv, **more):
        started.append(popen(*argv, **more))
        return started[-1]

    monkeypatch.setattr(scenarios.subprocess, "Popen", note)
    monkeypatch.setattr(lab, "faults", lambda: {"F1": lambda: started[-1].kill()})
    record = run(lab, tmp_path, scenario("F1"))
    assert record["problems"] == ["abr noc load failed: it said nothing"]


def test_the_command(lab, tmp_path, monkeypatch):
    book = tmp_path / "scenarios.yaml"
    book.write_text(
        "scenarios:\n"
        "  X1: {title: x, fault: none, seconds: 2, at_most: {failed: 0}}\n"
        "  X2: {title: x, fault: none, seconds: 2, at_most: {failed: 0}, path: hub west}\n"
        "  X4: {title: x, fault: F8, seconds: 2}\n"
        "groups: {both: {scenarios: [X2, X1], lateness: 0.5}}\n"
    )
    monkeypatch.setattr(gen, "RUN", lab.run)
    monkeypatch.setattr(gen, "FILE", lab.run.parent / "lab.yaml")
    monkeypatch.setattr(scenarios, "FILE", book)
    monkeypatch.setattr("abr.RUNS", tmp_path / "runs")
    monkeypatch.setattr(scenarios, "TRIES", 2)

    def abr(*argv):
        done = CliRunner().invoke(app, ["lab", "scenario", *argv])
        return done.exit_code, done.stdout, done.stderr

    good = "PASS X1: 0 of 40 failed\n"
    bad = "FAIL X2: 0 of 40 failed; the path did not change to hub west\n"
    assert abr("X1", "--group", "both") == (0, good, "")
    assert abr("--group", "both", "--repeat", "2") == (1, (bad + good) * 2, "")
    numbers = [folder.name[-4:] for folder in sorted((tmp_path / "runs").iterdir())]
    assert numbers == ["X1-1", "X2-1", "X1-1", "X2-2", "X1-2"]
    ended = "INFO X4: does not count: the session of east.example with noc.example ended\n"
    assert abr("X4", "--group", "both") == (1, ended * 2 + "FAIL X4: no run counts\n", "")
    assert abr("X3") == (1, "", "error: there is no scenario X3, only X1, X2, X4\n")
    assert abr() == (1, "", "error: name scenarios or a group\n")
