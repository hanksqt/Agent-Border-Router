"""Phase 7: five domains as processes, found through DNS, and the first failures."""

from __future__ import annotations

import atexit
import re
from functools import cache
from typing import Any

import yaml

from abr import ROOT, RUNS
from abr.checks.common import Verdict, ci_run, local_tests, tested
from abr.checks.report import Check
from abr.config import load
from abr.lab import gen
from abr.lab.backend import NOC, READY, LocalBackend
from abr.lab.clab import renew
from abr.lab.scenarios import FILE, Runner, Scenarios, verdict

FILES = {"run.json", "requests.jsonl", "events.jsonl", "executions.jsonl"}
FAULTS = ["F1", "F2", "F3", "F4", "F6", "F7", "F8"]

runs: list[dict[str, Any]] = []  # the records of this check, also of runs that do not count
shown = local_tests("test_discovery")


@cache
def lab() -> LocalBackend:
    """The local lab from the start, stopped when this program ends. Its keys last a day."""
    LocalBackend(gen.FILE, gen.RUN).down()
    try:
        gen.check(gen.FILE, gen.RUN)
    except ValueError:
        renew(gen.FILE, gen.RUN)
    lab = LocalBackend(gen.FILE, gen.RUN)
    atexit.register(lab.down)
    return lab


def up() -> tuple[bool, str]:
    seconds = lab().up()
    states = [
        one["state"]
        for domain in lab().gateways
        for one in lab().admin(domain, "GET", "/summary")["neighbors"]
    ]
    done = states.count("established")
    return done == len(states) == 12 and seconds < READY, (
        f"{done} of {len(states)} session ends established after {seconds:.1f} s "
        f"(limit {READY:.0f})"
    )


def discovery() -> tuple[bool, str]:
    """In this lab, and in the tests also with an answer that is wrong."""
    for domain, gateway in lab().gateways.items():
        events = [one for one in lab().read(gateway, "events") if one["ev"] == "discovered"]
        if lost := lab().lab.roles(domain).keys() - {one["neighbor"] for one in events}:
            return False, f"{gateway} did not find {', '.join(sorted(lost))}"
    return shown(
        "test_discovery",
        "test_a_wrong_answer_ends_in_a_name_error",
        "every neighbor found through SVCB, wrong DNS answer ends in a TLS name error",
    )()


def routes() -> tuple[bool, str]:
    """Compared with the table in the spec, not with what the code expects."""
    section = (ROOT / "PROJECT_SPEC.md").read_text().partition("\n### 4.5 ")[2].partition("\n### ")
    row = r"^\| `(\S+/\S+)` \| (yes|no) \| [^|]+ \| ([a-z ]+) \| (\d+) \|"
    table = {
        (name, safe == "yes", path, int(preference))
        for name, safe, path, preference in re.findall(row, section[0], re.M)
    }
    best = {
        (
            one["capability"],
            one["safe"],
            " ".join(domain.removesuffix(".example") for domain in one["path"][::-1]),
            one["preference"],
        )
        for one in lab().admin(NOC, "GET", "/routes")["routes"]
        if one["best"]
    }
    if wrong := best ^ table:
        return False, f"only in the lab or only in Section 4.5: {sorted(wrong)}"
    return len(table) == 4, f"gw-noc has exactly the {len(table)} routes of Section 4.5"


@cache
def runner() -> Runner:
    return Runner(lab(), RUNS)


def scenario(name: str) -> Verdict:
    """One run with the limits of Section 8.1, or more if the first ones do not count."""

    def check() -> tuple[bool, str]:
        [(_, one, lateness)] = load(FILE, Scenarios).choose([name], None)
        for record in runner().run(name, one, lateness, 1):
            runs.append(record)
        return verdict(record)

    return check


def twice() -> tuple[bool, str]:
    if missing := set(FAULTS) - {one["scenario"] for one in runs}:
        return False, f"{', '.join(sorted(missing))} did not run"
    count = sum(one["metrics"]["twice"] for one in runs if not one["parameters"]["safe"])
    return count == 0, f"{count} change requests executed twice in all runs"


def complete() -> tuple[bool, str]:
    for one in runs:
        files = {file.name for file in (RUNS / one["run"]).iterdir() if file.stat().st_size}
        if files != FILES:
            return False, f"{one['run']} has only {', '.join(sorted(files))}"
    return len(runs) >= len(FAULTS), "every run folder has its 4 files"


def ci() -> tuple[bool, str]:
    jobs = {job["name"]: job["conclusion"] for job in ci_run()["jobs"]}
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    nowhere = workflow["env"]["DOCKER_HOST"] == "unix:///nonexistent.sock"
    result = "green" if jobs.get("local-lab") == "success" else jobs.get("local-lab", "missing")
    socket = "unreachable" if nowhere else "within reach"
    return result == "green" and nowhere, f"job local-lab {result}, Docker socket {socket}"


CHECKS: list[Check] = [
    (
        "gen.consistent",
        tested(
            "lab.yaml and abr.clab.yml agree on 12 nodes, 11 links, 22 addresses",
            test_lab_data="lab_yaml_and_the_topology_agree",
        ),
    ),
    (
        "gen.no_circle",
        tested(
            "provider relationships have no circle",
            test_lab_data="a_circle_of_providers the_relationships_of_section_4_5",
        ),
    ),
    ("lab.up", up),
    ("dns.discovery", discovery),
    ("lab.routes", routes),
    *((name, scenario(name)) for name in FAULTS),
    ("exec.twice", twice),
    ("runs.complete", complete),
    ("ci", ci),
]
