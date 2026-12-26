"""Phase 8: the lab in containers, and what a cut, a long or a bad line does to it."""

from __future__ import annotations

import re
from functools import cache

from abr import LabNotReady
from abr.checks.common import Verdict, sh, tested
from abr.checks.lab import LabChecks
from abr.checks.report import Check
from abr.lab import gen
from abr.lab.clab import ClabBackend

FAULTS = [*(f"F{n}" for n in range(1, 9)), "N1", "N2", "N3"]
# What tests/lab/test_faults.py shows with pings, before the numbers under load mean anything
PINGS = {
    "F5": "a_link_that_is_cut",
    "F8": "nobody_is_told_that_a_link_is_cut",
    "N1": "a_long_distance",
    "N2": "one_way_loss",
    "N3": "a_bad_line",
}
GIB = {"": 2**-30, "Ki": 2**-20, "Mi": 2**-10, "Gi": 1}


@cache
def lab() -> ClabBackend:
    lab = ClabBackend(gen.FILE, gen.RUN)
    if len(lab.look()) != 12:
        raise LabNotReady("the lab is not up, run make lab-up")
    return lab


checks = LabChecks(lab, 20, FAULTS)


def nodes() -> tuple[bool, str]:
    lab()
    detail = "12 containers running, 11 links"
    return tested(detail, "lab", test_topology="all_nodes_and_links")()


def memory() -> tuple[bool, str]:
    """As Docker counts it, without the file cache."""
    stats = sh("docker", "stats", "--no-stream", "--format", "{{.MemUsage}}", *lab().look())
    used = re.findall(r"^([\d.]+)([KMG]i|)B / ", stats, re.M)
    total = sum(float(number) * GIB[unit] for number, unit in used)
    return len(used) == 12 and total < 2, f"{total:.1f} GiB for all nodes (limit 2)"


def scenario(name: str) -> Verdict:
    run = checks.scenario(name)
    if name not in PINGS:
        return run
    pings = tested("", "lab", test_faults=PINGS[name])

    def check() -> tuple[bool, str]:
        good, why = pings()
        return run() if good else (good, why)

    return check


def bad_line() -> tuple[None, str]:
    return None, scenario("N3")()[1]


CHECKS: list[Check] = [
    ("clab.nodes", nodes),
    (
        "clab.isolation",
        tested(
            "from noc-ops 203.0.113.6:8443 and 10.20.0.10:9443 unreachable, "
            "gw.noc.example:8443 reachable",
            "lab",
            test_topology="a_client_reaches_nothing_but_its_own_gateway "
            "an_agent_reaches_nothing_but_its_own_gateway only_the_client_has_a_way_out",
        ),
    ),
    (
        "clab.forwarding",
        tested(
            "ip_forward is 1 on inet and 0 on all other nodes",
            "lab",
            test_topology="only_inet_forwards",
        ),
    ),
    ("clab.memory", memory),
    ("lab.up", checks.up),
    ("lab.routes", checks.routes),
    *((name, scenario(name)) for name in FAULTS if name != "N3"),
    ("N3", bad_line),
    ("exec.twice", checks.twice),
    (
        "capture",
        tested(
            "ABRP and TLS decoded from the capture, 0 malformed",
            "lab",
            test_capture="a_session_from_its_first_message a_request_in_clear_text "
            "nothing_is_malformed",
        ),
    ),
]
