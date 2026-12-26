"""Scenarios: load, a fault, and what came of it (Sections 4.13, 7.6, 7.7 and 8.1)."""

from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
import time
from collections import Counter, defaultdict
from collections.abc import Collection, Iterator, Sequence
from contextlib import suppress
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from statistics import median
from typing import Annotated, Any, Self

from pydantic import AfterValidator, field_validator, model_validator

from abr import ROOT, LabNotReady, jsonl
from abr.config import Name, OfferName, Section
from abr.dataplane.errors import Code
from abr.lab.backend import NOC, ROGUE, Backend
from abr.names import Capability

FILE = ROOT / "lab/scenarios.yaml"

FAULT_AFTER = 3.0  # seconds after the first request
LATE = 11.0  # seconds: the start limit of 3.20, and one more for the clocks
PATIENCE = 90.0  # seconds, longer than any client waits for its last answer
TRIES = 3

type Record = dict[str, Any]  # a run.json, or one line of another file


# What came of it


def measure(
    capability: str,
    t0: float,
    healed: float,
    requests: Collection[Record],
    events: Collection[Record],
    executions: Collection[Record],
) -> Record:
    """All metrics of Section 7.6 from the files of one run."""
    requests = sorted(requests, key=lambda one: one["sent"])
    failed = [one for one in requests if one["error"]]
    errors = Counter(one["error"] for one in failed)

    routes = [
        one
        for one in events
        if (one["ev"], one["domain"], one.get("capability")) == ("best_changed", NOC, capability)
        and t0 <= one["t"] < healed
    ]
    route = max(routes, key=lambda one: one["t"], default=None)

    # If nothing failed, the old way was good until the new one was there
    moved = max([t0, *(one["sent"] for one in failed)]) if failed else route and route["t"]
    good = next((one for one in requests if moved and one["sent"] > moved), None)

    ends = Counter(
        (one["domain"], one["neighbor"])
        for one in events
        if one["ev"] == "session_down" and t0 <= one["t"] < healed
    )
    before, after = (
        [one["seconds"] for one in requests if not one["error"] and (one["sent"] < t0) == early]
        for early in (True, False)
    )

    begun: dict[str, float] = {}
    followed: Counter[str] = Counter()
    for one in requests:
        first = begun.setdefault(one["task"], one["sent"])
        if first < t0 <= one["sent"] and one["by"]:
            followed[one["by"]] += 1

    asked = {one["message"]: one for one in requests}
    late = set()
    agents = defaultdict(set)
    for one in executions:
        if request := asked.get(one["message"]):
            if one["t"] - request["sent"] > LATE:
                late.add(one["message"])
            if request["task"]:
                agents[request["task"]].add(one["agent"])
    times = Counter(one["message"] for one in executions)

    refused = Counter(
        one["reason"]
        for one in events
        if one["domain"] == NOC
        and one["t"] < healed
        and (one["ev"] == "route_refused" or one.get("reason") == "CARD_DIGEST_MISMATCH")
    )

    return {
        "requests": len(requests),
        "failed": len(failed),
        "errors": dict(errors),
        "unknown": errors[Code.OUTCOME_UNKNOWN.name],
        "by": dict(Counter(one["by"] for one in requests if one["by"])),
        "reroute": round(good["sent"] + good["seconds"] - t0, 4) if good else None,
        "control_reroute": round(route["t"] - t0, 4) if route else None,
        "path": " ".join(name.split(".")[0] for name in route["path"][::-1]) if route else None,
        # Both ends write down that a session is lost, or only one of them
        "lost": sum(max(ends[a, b], ends[b, a]) for a, b in {tuple(sorted(pair)) for pair in ends}),
        "slower": round(median(after) - median(before), 4) if before and after else None,
        "asked_again": sum(one["ev"] == "asked_again" for one in events),
        "followed": dict(followed),
        "twice": sum(count > 1 for count in times.values()),
        "moved": sum(len(names) > 1 for names in agents.values()),
        "late": len(late),
        "seen": sum((one["ev"], one["domain"]) == ("seen", ROGUE) for one in events),
        "refused": dict(refused),
    }


def problems(
    t0: float,
    healed: float,
    requests: Collection[Record],
    events: Collection[Record],
    drops: Collection[tuple[str, str]],
    lateness: float,
    shut: Collection[tuple[str, str]],
) -> list[str]:
    """Why a run does not count (Section 7.6)."""
    found = []
    off = [abs(one["sent"] - one["planned"]) for one in requests]
    if bad := [seconds for seconds in off if seconds > lateness]:
        worst = f"the worst one {max(bad) * 1000:.0f} ms off"
        found.append(f"{len(bad)} of {len(off)} messages were not sent on time, {worst}")
    if early := sum(bool(one["error"]) and one["sent"] + one["seconds"] < t0 for one in requests):
        found.append(f"{early} messages failed before the fault")
    may_end, closed = ({tuple(sorted(pair)) for pair in pairs} for pairs in (drops, shut))
    ended = set()
    for one in events:
        if one["ev"] == "session_down" and one["t"] < healed:
            pair = tuple(sorted((one["domain"], one["neighbor"])))
            if pair not in closed and (one["t"] < t0 or pair not in may_end):
                ended.add(pair)
    return found + [f"the session of {one} with {other} ended" for one, other in sorted(ended)]


def verdict(record: Record) -> tuple[bool, str]:
    """Whether a run was a success, and the line for it."""
    if record["problems"]:
        return False, f"does not count: {', '.join(record['problems'])}"
    metrics, at_most, at_least = record["metrics"], record["at_most"], record["at_least"]
    shown = dict.fromkeys([*at_least, *at_most, *record["show"]])  # in this order
    missed = []
    for name, limit in at_most.items():
        value = value_of(metrics, name)
        if value is None or value > limit:
            missed.append(f"{name} is {value}, the limit is {limit:g}")
    for name, limit in at_least.items():
        value = value_of(metrics, name)
        if value is None or value < limit:
            missed.append(f"{name} is {value}, but at least {limit:g} has to be")
    path, wanted = metrics["path"], record["path"]
    if wanted is not None and path is None:
        missed.append(f"the path did not change to {wanted or 'none'}")
    elif wanted is not None and path != wanted:
        missed.append(f"the path is {path or 'none'} and not {wanted or 'none'}")

    said = []
    if "failed" in shown:
        limit = f" (limit {at_most['failed']:g})" if at_most.get("failed") else ""
        said.append(f"{metrics['failed']} of {metrics['requests']} failed{limit}")
    if "requests" in shown:
        said.append(f"{metrics['requests']} messages sent")
    for name in shown:
        if name.startswith("by."):
            said.append(f"{value_of(metrics, name)} answered by {name[3:]}")
    if "seen" in shown:
        said.append(f"{metrics['seen']} seen by gw-rogue")
    if metrics["refused"]:
        said.append(f"refused as {' and '.join(metrics['refused'])}")
    if "unknown" in shown:
        said.append(f"{metrics['unknown']} outcome unknown")
    if "reroute" in at_most and metrics["reroute"] is not None:
        said.append(f"reroute {metrics['reroute']:.2f} s (limit {at_most['reroute']:g})")
    if "control_reroute" in at_most and metrics["control_reroute"] is not None:
        limit = f"(limit {at_most['control_reroute']:g})"
        said.append(f"last route change after {metrics['control_reroute']:.2f} s {limit}")
    if "asked_again" in shown:
        said.append(f"{metrics['asked_again']} asked again")
    if "lost" in shown:
        sessions = {0: "no session", 1: "1 session"}.get(
            metrics["lost"], f"{metrics['lost']} sessions"
        )
        said.append(f"{sessions} lost in {record['healed'] - record['t0']:.0f} s")
    if "slower" in shown and metrics["slower"] is not None:
        said.append(f"median request time grows by {metrics['slower'] * 1000:.0f} ms")
    if "path" in shown:
        said.append(f"path is {path}")
    if metrics["followed"]:
        said.append(f"follow-up answered by {' and '.join(metrics['followed'])} over {path}")
    return not missed, "; ".join(filter(None, [", ".join(said), *missed]))


def value_of(metrics: Record, name: str) -> Any:
    """A metric that counts several things has a part for each, as in by.agent-west."""
    first, dot, part = name.partition(".")
    return metrics[first].get(part, 0) if dot else metrics[first]


# lab/scenarios.yaml

METRICS = measure("", 0, 0, [], [], [])


def _known(limits: dict[str, float]) -> dict[str, float]:
    for name in limits:
        first, dot, _ = name.partition(".")
        if first not in METRICS or isinstance(METRICS[first], dict) != bool(dot):
            raise ValueError(f"no metric is {name}")
    return limits


type Limits = Annotated[dict[str, float], AfterValidator(_known)]


class Scenario(Section):
    title: str
    fault: str
    capability: OfferName = Capability.parse("netops.example/change.apply")
    safe: bool = False
    rate: float = 20  # requests per second
    seconds: float = 12
    work: float = 0.02  # seconds
    pause: float | None = None  # seconds until each task gets a second message
    fault_first: bool = False  # before the first request, and not 3 s after it
    switches: dict[Name, dict[str, Any]] = {}  # of the gateways, for this run (Section 4.16)
    shut: tuple[tuple[Name, Name], ...] = ()  # sessions that are closed before anything begins
    path: str | None = None
    drops: tuple[tuple[Name, Name], ...] = ()
    at_most: Limits = {}
    at_least: Limits = {}
    show: tuple[str, ...] = ()  # metrics without a limit that belong into the line of the result

    @field_validator("show")
    @classmethod
    def _metrics(cls, names: tuple[str, ...]) -> tuple[str, ...]:
        if wrong := set(names) - METRICS.keys():
            raise ValueError(f"no metric is {', '.join(wrong)}")
        return names


class Group(Section):
    scenarios: tuple[str, ...] = ()
    lateness: float = 0.02  # seconds that a message may be off
    at_most: dict[str, Limits] = {}  # instead of those of the scenario


class Scenarios(Section):
    scenarios: dict[str, Scenario]
    groups: dict[str, Group]

    @model_validator(mode="after")
    def _fits_together(self) -> Self:
        for group in self.groups.values():
            for name in [*group.scenarios, *group.at_most]:
                if name not in self.scenarios:
                    raise ValueError(f"no scenario is {name}")
        return self

    def choose(self, names: Sequence[str], group: str | None) -> list[tuple[str, Scenario, float]]:
        """These, or all of a group. The scenarios have all their limits, and the lateness."""
        if group is not None and group not in self.groups:
            raise ValueError(f"there is no group {group}, only {', '.join(self.groups)}")
        rules = self.groups[group] if group is not None else Group()
        if not (names := names or rules.scenarios):
            raise ValueError("name scenarios or a group")
        chosen = []
        for name in names:
            if name not in self.scenarios:
                known = ", ".join(self.scenarios)
                raise ValueError(f"there is no scenario {name}, only {known}")
            one = self.scenarios[name]
            never = ["late"] if one.safe else ["late", "twice", "moved"]
            limits = dict.fromkeys(never, 0.0) | one.at_most | rules.at_most.get(name, {})
            chosen.append((name, one.model_copy(update={"at_most": limits}), rules.lateness))
        return chosen


# One run


class Runner:
    """Runs scenarios in one lab, and writes a folder for each run into `runs`."""

    def __init__(self, backend: Backend, runs: Path) -> None:
        self._backend, self._runs = backend, runs
        backend.stop()  # what runs could be older than the code whose commit is written down
        self._facts = {"commit": _commit(), "machine": _machine()}

    def run(self, name: str, scenario: Scenario, lateness: float, number: int) -> Iterator[Record]:
        """The records of up to three tries. Only the last one can count."""
        for _ in range(TRIES):
            record = self._once(name, scenario, lateness, number)
            yield record
            if not record["problems"]:
                return

    def _once(self, name: str, scenario: Scenario, lateness: float, number: int) -> Record:
        backend, one = self._backend, scenario
        backend.up()
        start = time.time()
        when = f"{datetime.fromtimestamp(start, UTC):%Y%m%dT%H%M%S.%f}"[:-3]  # milliseconds
        for domain, switches in one.switches.items():
            backend.admin(domain, "POST", "/lab", **switches)
        for domain, neighbor in one.shut:
            backend.admin(domain, "POST", "/neighbor", domain=neighbor, action="shut")
        wrong: list[str] = []
        t0 = backend.fault(one.fault) if one.fault_first else None

        run = f"{when}Z-{backend.name}-{name}-{number}"
        folder = self._runs / run
        folder.mkdir(parents=True)
        file = folder / "requests.jsonl"
        plan = ["--rate", one.rate, "--seconds", one.seconds, "--work", one.work]
        plan += [] if one.pause is None else ["--pause", one.pause]
        command = backend.noc("load", str(one.capability), *map(str, plan))
        with (
            file.open("wb") as output,
            subprocess.Popen(
                command, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.PIPE, text=True
            ) as load,
        ):
            try:
                if t0 is None:
                    backend.wait([], partial(self._no_answer, load, file))
                    wrong = [f"before the fault, {one}" for one in backend.missing()]
                    first = next(jsonl.read(file))["planned"]
                    time.sleep(max(0.0, first + FAULT_AFTER - time.time()))
                    t0 = backend.fault(one.fault)
                _, said = load.communicate(timeout=one.seconds + (one.pause or 0) + PATIENCE)
            except subprocess.TimeoutExpired:
                raise LabNotReady("abr noc load did not end") from None
            finally:
                load.kill()
        if load.returncode and one.at_most.get("requests") != 0:  # with 0 it has to give up
            wrong.append(_failed(said))

        healed = time.time()
        try:
            # A frozen role does what is left of its work only now, and that counts, too
            backend.heal()
        finally:
            backend.collect(folder, start)
        requests, events, executions = (
            list(jsonl.read(folder / f"{kind}.jsonl"))
            for kind in ("requests", "events", "executions")
        )
        record = {
            "run": run,
            "scenario": name,
            "backend": backend.name,
            "number": number,
            "parameters": one.model_dump(
                mode="json", exclude={"path", "at_most", "at_least", "show"}
            ),
            **self._facts,
            "start": start,
            "t0": t0,
            "healed": healed,
            "metrics": measure(str(one.capability), t0, healed, requests, events, executions),
            "path": one.path,
            "at_most": one.at_most,
            "at_least": one.at_least,
            "show": one.show,
            "lateness": lateness,
            "problems": wrong
            + problems(t0, healed, requests, events, one.drops, lateness, one.shut),
        }
        (folder / "run.json").write_text(json.dumps(record, indent=2) + "\n")
        return record

    def _no_answer(self, load: subprocess.Popen[str], file: Path) -> list[str]:
        if any(jsonl.read(file)):
            return []
        if load.poll() is not None:
            raise LabNotReady(_failed(load.stderr.read() if load.stderr else ""))
        return ["abr noc load has no answer yet"]


def _failed(said: str) -> str:
    return f"abr noc load failed: {(said.strip() or 'it said nothing').splitlines()[-1]}"


def _commit() -> str | None:
    """With -dirty if the files are not those of the commit. None if this is no git repository."""
    if git := shutil.which("git"):
        command = [git, "-C", str(ROOT), "describe", "--always", "--dirty", "--abbrev=40"]
        done = subprocess.run([*command, "--exclude=*"], capture_output=True, text=True)
        return done.stdout.strip() or None
    return None


def _machine() -> Record:
    """What a reader has to know to compare numbers. Not whose machine it is."""
    model = None
    with suppress(OSError):
        model = re.search(r"^model name\s*: (.+)$", Path("/proc/cpuinfo").read_text(), re.M)
    return {
        "cpu": model and model[1],
        "cpus": os.cpu_count(),
        "memory_gib": round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30, 1),
        "kernel": platform.release(),
        "python": platform.python_version(),
    }
