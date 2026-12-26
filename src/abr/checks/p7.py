"""Phase 7: five domains as processes, found through DNS, and the first failures."""

from __future__ import annotations

import atexit
from functools import cache

import yaml

from abr import ROOT, RUNS
from abr.checks.common import ci_run, local_tests, tested
from abr.checks.lab import LabChecks
from abr.checks.report import Check
from abr.lab import gen
from abr.lab.backend import READY, LocalBackend
from abr.lab.clab import renew

FILES = {"run.json", "requests.jsonl", "events.jsonl", "executions.jsonl"}
FAULTS = ["F1", "F2", "F3", "F4", "F6", "F7", "F8"]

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


checks = LabChecks(lab, READY, FAULTS)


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


def complete() -> tuple[bool, str]:
    for one in checks.runs:
        files = {file.name for file in (RUNS / one["run"]).iterdir() if file.stat().st_size}
        if files != FILES:
            return False, f"{one['run']} has only {', '.join(sorted(files))}"
    return len(checks.runs) >= len(FAULTS), "every run folder has its 4 files"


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
    ("lab.up", checks.up),
    ("dns.discovery", discovery),
    ("lab.routes", checks.routes),
    *((name, checks.scenario(name)) for name in FAULTS),
    ("exec.twice", checks.twice),
    ("runs.complete", complete),
    ("ci", ci),
]
