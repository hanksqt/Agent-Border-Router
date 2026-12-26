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
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from functools import partial
from math import ceil
from pathlib import Path
from statistics import median
from typing import Annotated, Any, Self

from pydantic import AfterValidator, Field, field_validator, model_validator

from abr import ROOT, LabNotReady, jsonl
from abr.config import Name, OfferName, Section
from abr.dataplane.errors import Code
from abr.lab.backend import NOC, ROGUE, ROUTES, Backend
from abr.names import Capability

FILE = ROOT / "lab/scenarios.yaml"

FAULT_AFTER = 3.0  # seconds after the first request
LATE = 11.0  # seconds: the start limit of 3.20, and one more for the clocks
PATIENCE = 90.0  # seconds, longer than any client waits for its last answer
CALM = 20.0  # seconds after the fault, then a watched gateway only does what it always has to do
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
    usage: Record | None = None,
) -> Record:
    """All metrics of Section 7.6 from the files of one run."""
    requests = sorted(requests, key=lambda one: one["sent"])
    failed = [one for one in requests if one["error"]]
    good = [one for one in requests if not one["error"]]
    errors = Counter(one["error"] for one in failed)
    unknown = errors[Code.OUTCOME_UNKNOWN.name]
    times = Counter(one["message"] for one in executions)
    wrong = {("never done", True), ("TASK_STATE_COMPLETED", False)}  # the agent knows better
    settled = sum(
        one.get("settled") is not None and (one["settled"], one["message"] in times) not in wrong
        for one in failed
    )
    took = sorted(one["seconds"] * 1000 for one in good)

    routes = [
        one
        for one in events
        if (one["ev"], one["domain"], one.get("capability")) == ("best_changed", NOC, capability)
        and t0 <= one["t"] < healed
    ]
    route = max(routes, key=lambda one: one["t"], default=None)

    # If nothing failed, the old way was good until the new one was there
    moved = max([t0, *(one["sent"] for one in failed)]) if failed else route and route["t"]
    back = next((one for one in requests if moved and one["sent"] > moved), None)

    new: dict[str, float] = {}  # names that gw-noc has not heard of before, and when it did
    for one in events:
        if (one["ev"], one["domain"]) == ("best_changed", NOC) and t0 <= one["t"] < healed:
            if one["via"] and (name := one["capability"]) not in ROUTES:
                new[name] = min(one["t"], new.get(name, healed))

    ends = Counter(
        (one["domain"], one["neighbor"])
        for one in events
        if one["ev"] == "session_down" and t0 <= one["t"] < healed
    )
    before, after = (
        [one["seconds"] for one in good if (one["sent"] < t0) == early] for early in (True, False)
    )

    begun: dict[str, float] = {}
    followed: Counter[str] = Counter()
    for one in requests:
        first = begun.setdefault(one["task"], one["sent"])
        if first < t0 <= one["sent"] and one["by"]:
            followed[one["by"]] += 1

    asked = {one["message"]: one for one in requests}
    waited: dict[str, float] = {}  # the longest time until an agent began
    agents = defaultdict(set)
    for one in executions:
        if request := asked.get(one["message"]):
            wait = one["t"] - request["sent"]
            waited[one["message"]] = max(wait, waited.get(one["message"], wait))
            if request["task"]:
                agents[request["task"]].add(one["agent"])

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
        "unknown": unknown,
        "settled": settled,
        "unsettled": unknown - settled,
        "recovered": sum(one["sent"] > failed[0]["sent"] for one in good) if failed else 0,
        "by": dict(Counter(one["by"] for one in requests if one["by"])),
        "median": round(median(took), 1) if took else None,
        "p99": round(took[ceil(len(took) * 0.99) - 1], 1) if took else None,
        "reroute": round(back["sent"] + back["seconds"] - t0, 4) if back else None,
        "control_reroute": round(route["t"] - t0, 4) if route else None,
        "path": " ".join(name.split(".")[0] for name in route["path"][::-1]) if route else None,
        # Both ends write down that a session is lost, or only one of them
        "lost": sum(max(ends[a, b], ends[b, a]) for a, b in {tuple(sorted(pair)) for pair in ends}),
        "slower": round(median(after) - median(before), 4) if before and after else None,
        "learned": len(new),
        "converged": round(max(new.values()) - t0, 4) if new else None,
        "asked_again": sum(one["ev"] == "asked_again" for one in events),
        "followed": dict(followed),
        "twice": sum(count > 1 for count in times.values()),
        "moved": sum(len(names) > 1 for names in agents.values()),
        "late": sum(wait > LATE for wait in waited.values()),
        "delay": round(max(waited.values()), 2) if waited else None,
        "too_late": sum(
            one["ev"] == "request_failed" and one["reason"] == "TOO_LATE" and one["domain"] != NOC
            for one in events
        ),
        "seen": sum((one["ev"], one["domain"]) == ("seen", ROGUE) for one in events),
        "refused": dict(refused),
        "cpu": round(100 * usage["cpu"] / usage["seconds"], 2) if usage else None,
        "memory": round(usage["memory"] / 2**20) if usage else None,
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
    # Every scenario has a limit of 0 for these three. They need words only if it is about them
    quiet = {"twice", "moved", "late"} - {*at_least, *record["show"]}
    if "failed" in shown:
        limit = f" (limit {at_most['failed']:g})" if at_most.get("failed") else ""
        said.append(f"{metrics['failed']} of {metrics['requests']} failed{limit}")
    if "recovered" in shown:
        said.append(f"{metrics['recovered']} answered after the first failure")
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
    if "settled" in shown:
        said.append(f"{metrics['settled']} of them settled")
    if "twice" in shown and "twice" not in quiet:
        said.append(f"{metrics['twice']} executed twice")
    if "too_late" in shown:
        said.append(f"{metrics['too_late']} refused as TOO_LATE")
    if "late" in shown and "late" not in quiet:
        said.append(f"{metrics['late']} ran late")
    if "delay" in shown and metrics["delay"] is not None:
        said.append(f"the last one {metrics['delay']:.1f} s after it was sent")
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
    if "learned" in shown:
        said.append(f"{metrics['learned']} new names")
    if "converged" in at_most and metrics["converged"] is not None:
        limit = f"(limit {at_most['converged']:g})"
        said.append(f"at gw-noc after {metrics['converged']:.2f} s {limit}")
    if "memory" in shown and metrics["memory"] is not None:
        said.append(f"{record['parameters']['watch']} uses {metrics['memory']:.0f} MiB")
    if "cpu" in shown and metrics["cpu"] is not None:
        said.append(f"and then {metrics['cpu']:.1f} percent of a core")
    if "median" in shown and metrics["median"] is not None:
        said.append(f"median {metrics['median']:.1f} ms")
    if "p99" in shown and metrics["p99"] is not None:
        said.append(f"99th percentile {metrics['p99']:.1f} ms")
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
    rate: float = Field(default=20, ge=0)  # requests per second. With 0 nobody asks for anything
    seconds: float = 12
    work: float = 0.02  # seconds
    pause: float | None = None  # seconds until each task gets a second message
    ask: bool = False  # the client finds out what became of requests without an answer
    straight: bool = False  # from gw-east to its agent, without a gateway in between
    fault_first: bool = False  # before the first request, and not 3 s after it
    heal_after: float | None = Field(default=None, gt=0)  # seconds, while the requests go on
    watch: str | None = None  # what this role needs once the fault is CALM seconds old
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
            never = {"late"} if one.safe else {"late", "twice", "moved"}
            # A rule is missing on purpose if the scenario asks for what that rule prevents
            never -= {"twice", "moved"} if "twice" in one.at_least else one.at_least.keys()
            limits = dict.fromkeys(sorted(never), 0.0)
            limits |= one.at_most | rules.at_most.get(name, {})
            chosen.append((name, one.model_copy(update={"at_most": limits}), rules.lateness))
        return chosen


# One run


class Runner:
    """Runs scenarios in one lab, and writes a folder for each run into `runs`."""

    def __init__(self, backend: Backend, runs: Path) -> None:
        self._backend, self._runs = backend, runs
        backend.stop()  # what runs could be older than the code whose commit is written down
        self._facts = {"commit": _commit(), "machine": _machine() | backend.versions()}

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
        healed = usage = None
        with self._load(one, file) as load:
            if t0 is None:
                wrong = self._before_the_fault(one, load, file)
                t0 = backend.fault(one.fault)
            if one.heal_after:
                _sleep_until(t0 + one.heal_after)
                healed = time.time()
                backend.heal()
            if one.watch:
                _sleep_until(t0 + CALM)
                began, (cpu, _) = time.monotonic(), backend.usage(one.watch)
            if load:
                try:
                    _, said = load.communicate(timeout=one.seconds + (one.pause or 0) + PATIENCE)
                except subprocess.TimeoutExpired:
                    raise LabNotReady("abr noc load did not end") from None
                if load.returncode and one.at_most.get("requests") != 0:  # then it has to give up
                    wrong.append(_failed(said))
            else:
                _sleep_until(t0 + one.seconds)
            if one.watch:
                used, memory = backend.usage(one.watch)
                seconds = time.monotonic() - began
                usage = {"seconds": seconds, "cpu": used - cpu, "memory": memory}

        healed = healed or time.time()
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
            "usage": usage,
            "metrics": measure(
                str(one.capability), t0, healed, requests, events, executions, usage
            ),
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

    @contextmanager
    def _load(self, one: Scenario, file: Path) -> Iterator[subprocess.Popen[str] | None]:
        """The requests of this scenario, or None if there are none. They end with the block."""
        plan = ["--rate", one.rate, "--seconds", one.seconds, "--work", one.work]
        plan += [] if one.pause is None else ["--pause", one.pause]
        plan += ["--ask"] if one.ask else []
        from_there = self._backend.straight if one.straight else self._backend.noc
        command = from_there("load", str(one.capability), *map(str, plan))
        with file.open("wb") as output:
            if not one.rate:
                yield None
                return
            with subprocess.Popen(
                command, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.PIPE, text=True
            ) as load:
                try:
                    yield load
                finally:
                    load.kill()

    def _before_the_fault(
        self, one: Scenario, load: subprocess.Popen[str] | None, file: Path
    ) -> list[str]:
        """Waits until it is time. Returns what is wrong before that."""
        backend = self._backend
        if load:
            backend.wait([], partial(self._no_answer, load, file))
        # With closed sessions or other switches a lab is never healthy, but everything has to run
        found = backend.stopped() if one.shut or one.switches else backend.missing()
        if load:
            _sleep_until(next(jsonl.read(file))["planned"] + FAULT_AFTER)
        return [f"before the fault, {what}" for what in found]

    def _no_answer(self, load: subprocess.Popen[str], file: Path) -> list[str]:
        if any(jsonl.read(file)):
            return []
        if load.poll() is not None:
            raise LabNotReady(_failed(load.stderr.read() if load.stderr else ""))
        return ["abr noc load has no answer yet"]


def _sleep_until(when: float) -> None:
    time.sleep(max(0.0, when - time.time()))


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
