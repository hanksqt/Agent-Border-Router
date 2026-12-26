"""Phase 12: two tools that know nothing about ABRP. `python -m abr.checks.p12 tck` runs one."""

from __future__ import annotations

import subprocess
import sys
from collections import Counter
from functools import cache
from pathlib import Path
from xml.etree import ElementTree

import yaml

from abr import ROOT, LabNotReady
from abr.checks.common import sh
from abr.checks.report import Check, run_checks
from abr.lab import gen
from abr.lab.backend import EAST, NOC, LocalBackend

KIT, PYTHON = ROOT / "vendor/a2a-tck", ROOT / "vendor/tck-env/bin/python"
AGENT = [sys.executable, str(ROOT / "scripts/tck-agent.py")]
RUN = ROOT / "run/tck"  # a lab with files of its own, on the addresses of the local one
OFFERED, ASKED = "netops.example/change.apply", "netops.example/change.apply.srlinux"

# What the kit's own agent does not do. A gateway adds the headers for caching itself (3.19)
CARD = "tests.compatibility.agent_card.test_agent_card_caching.TestAgentCardCacheControl."
CACHING = {f"{CARD}test_cache_control_present", f"{CARD}test_cache_control_has_max_age"}
MEDIA = {
    "tests.compatibility.core_operations.test_requirements."
    "test_must_requirement[CORE-SEND-003-jsonrpc]"
}

type Outcomes = dict[str, str]  # for each test: passed, failure, error or skipped


def outcomes(report: Path) -> Outcomes:
    """From the JUnit file that the kit writes."""
    bad = ("failure", "error", "skipped")
    return {
        f"{test.get('classname')}.{test.get('name')}": next(
            (child.tag for child in test if child.tag in bad), "passed"
        )
        for test in ElementTree.parse(report).iter("testcase")  # noqa: S314 (pytest wrote it here)
    }


def failed(said: Outcomes) -> set[str]:
    return {test for test, outcome in said.items() if outcome in ("failure", "error")}


def lost(direct: Outcomes, through: Outcomes) -> list[str]:
    """What the agent can do alone and not behind the gateways."""
    good = [test for test, outcome in direct.items() if outcome == "passed"]
    return [test for test in good if through.get(test) != "passed"]


def kit(url: str, name: str) -> Outcomes:
    """Runs the whole kit against one agent. Its exit code only says whether a test failed."""
    if not PYTHON.exists():
        raise LabNotReady(f"{PYTHON.relative_to(ROOT)} is missing, run make tools-tck")
    report = RUN / f"{name}.xml"
    report.unlink(missing_ok=True)
    options = ["--sut-host", url, "--transport", "jsonrpc", "--", f"--junitxml={report}"]
    done = subprocess.run(
        [PYTHON, "run_tck.py", *options], cwd=KIT, capture_output=True, text=True, timeout=300
    )
    if not report.exists():
        raise AssertionError(f"the kit did not run: {(done.stderr or done.stdout)[-300:]}")
    return outcomes(report)


@cache
def direct() -> Outcomes:
    """The kit's own agent, without anything of ours in between."""
    RUN.mkdir(parents=True, exist_ok=True)
    with (
        (RUN / "agent.log").open("w") as log,
        subprocess.Popen(AGENT, stdout=subprocess.PIPE, stderr=log, text=True) as agent,
    ):
        try:
            if not (agent.stdout and agent.stdout.readline()):  # its first word is its address
                raise LabNotReady("the kit's own agent does not start")
            return kit("http://127.0.0.1:9999", "direct")
        finally:
            agent.terminate()


@cache
def lab() -> LocalBackend:
    LocalBackend(gen.FILE, gen.RUN).down()
    gen.generate(gen.FILE, RUN)
    return LocalBackend(gen.FILE, RUN)


@cache
def through() -> tuple[str, Outcomes]:
    """The same agent in the place of agent-east, behind noc, hub and east. And the path to it."""
    tck, file = lab(), RUN / "local/noc/gateway.yaml"
    config = yaml.safe_load(file.read_text())
    config["lab"]["plain_lan"] = True  # the kit has no certificate
    file.write_text(yaml.safe_dump(config))
    tck.commands["agent-east"] = [*AGENT, tck.commands["agent-east"][-1]]

    def path() -> str:
        for one in tck.admin(NOC, "GET", "/routes")["routes"]:
            if one["best"] and one["capability"] == OFFERED:
                return " ".join(domain.removesuffix(".example") for domain in one["path"][::-1])
        return "nowhere"

    def problems() -> list[str]:
        return [] if path() == "hub east" else [f"gw-noc goes to {path()}"]

    try:
        tck.up()
        tck.admin(NOC, "POST", "/neighbor", domain=EAST, action="shut")
        tck.wait(["gw-noc"], problems)
        lan = config["lan"]
        found = kit(f"http://{lan['address']}:{lan['port']}/cap/{ASKED}", "through")
        return path(), found
    finally:
        tck.down()


def alone() -> tuple[bool, str]:
    said = direct()
    numbers = f"{Counter(said.values())['passed']} passed, {len(failed(said))} failed"
    return failed(said) == CACHING | MEDIA, f"kit's own agent without ABRP, {numbers}"


def behind() -> tuple[bool, str]:
    path, said = through()
    count = Counter(said.values())
    return failed(said) == MEDIA and path == "hub east", (
        f"path {path}, {count['passed']} passed, {len(failed(said))} failed, "
        f"{count['skipped']} skipped"
    )


def compared() -> tuple[bool, str]:
    missing = lost(direct(), through()[1])
    return not missing, f"{', '.join(missing) or 'no test'} fails through ABRP that passes directly"


def found_in_dns() -> tuple[bool, str]:
    zones = lab()
    dns = zones.lab.dns
    try:
        zones.start("dns")
        said = sh(
            "uv", "run", "scripts/run-dns-aid.py", EAST, f"{dns.loopback}#{dns.loopback_port}"
        )
    finally:
        zones.down()
    return said == "gw a2a gw.east.example 8443", said or "the library found nothing"


CHECKS: list[Check] = [
    ("tck.direct", alone),
    ("tck.through", behind),
    ("tck.compare", compared),
    ("dnsaid.found", found_in_dns),
]

if __name__ == "__main__":
    one = sys.argv[1]
    sys.exit(run_checks(one, [check for check in CHECKS if check[0].startswith(f"{one}.")]))
