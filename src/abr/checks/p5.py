"""Phase 5: the routing core by itself, in random histories, and on two real sessions."""

from __future__ import annotations

import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

from abr import ROOT
from abr.checks.common import find, passed, pytest
from abr.checks.report import Check
from abr.core.reasons import Reason

RANDOM = "tests/property/test_core_random.py"
RUNS, PROCESSES = 1500, 8


def names(file: str) -> list[str]:
    """The names of all tests in a file, one per case. Raises if one of them fails."""
    return re.findall(r"^PASSED \S+?::(\w+)", pytest("-rA", file), re.M)


def reasons() -> tuple[bool, str]:
    section = (
        (ROOT / "PROJECT_SPEC.md").read_text().partition("\n### 3.13 ")[2].partition("\n### ")[0]
    )
    table = re.findall(r"^\| \d+ \| `(\w+)` \|", section, re.M)
    output = pytest("-rA", "tests/unit/test_checks.py")
    test = r"^PASSED \S+::test_every_check_refuses_with_its_code\[(\w+)\]"
    reached = set(re.findall(test, output, re.M))
    order = "as" if table == list(Reason) else "not as"
    detail = f"{len(reached)} of {len(table)} codes reached, order {order} in Section 3.13"
    return table == list(Reason) and reached == set(table), detail


def decision() -> tuple[bool, str]:
    needed = {
        "test_the_relationship_counts_before_the_length",
        "test_among_equals_the_shorter_path_wins_before_the_name",
        "test_among_equals_of_one_length_the_lower_name_wins",
        "test_the_highest_prefer_never_reaches_the_next_kind",
    }
    ok = needed <= set(names("tests/unit/test_decision.py"))
    return ok, "preference, path length, name, prefer stays inside its band"


def export() -> tuple[bool, str]:
    tests = names("tests/unit/test_export.py")
    cells = tests.count("test_who_hears_about_which_route")
    ok = cells == 12 and "test_only_what_is_on_the_export_list_is_told" in tests
    return ok, f"{cells} of 12 cells of the table in 3.15, default deny"


def latest_only() -> tuple[bool, str]:
    passed("tests/unit/test_export.py", "-k", "ten_changes_while_the_connection_is_busy")
    return True, "10 changes while the connection is busy give 1 message"


def max_routes() -> tuple[bool, str]:
    passed("-m", "local", "tests/local/test_routes.py", "-k", "route_1001")
    return True, "route 1001 ends the session with 6/1"


def random_runs() -> tuple[bool, str]:
    def part(number: int) -> str:
        seeds = f"{RUNS * number // PROCESSES}:{RUNS * (number + 1) // PROCESSES}"
        return pytest("-rP", RANDOM, "-k", "histories", "--seeds", seeds)

    with ThreadPoolExecutor(PROCESSES) as pool:
        outputs = "\n".join(pool.map(part, range(PROCESSES)))
    counts = re.findall(r"^(\d+) runs, (\d+) messages$", outputs, re.M)
    runs, messages = (sum(map(int, column)) for column in zip(*counts, strict=True))
    return runs == RUNS, f"{runs} runs, {messages:,} messages, all properties held"


def hidden_withdrawal() -> tuple[bool, str]:
    output = pytest("-rP", "tests/unit/test_core.py", "-k", "hidden_withdrawal")
    seconds = int(find(r"^route gone after (\d+) s$", output))
    return seconds <= 62, f"route gone after {seconds} s (limit 62)"


def planted_bugs() -> tuple[bool, str]:
    script = [sys.executable, "scripts/planted-bugs.py"]
    done = subprocess.run(script, capture_output=True, text=True, cwd=ROOT)
    lines = (done.stdout + done.stderr).strip().splitlines()
    missed = [line for line in lines if line.startswith("MISSED")]
    return done.returncode == 0, "; ".join([lines[-1], *missed])


def scale() -> tuple[bool, str]:
    output = pytest("-rP", RANDOM, "-k", "scale")
    return True, find(r"^(1000 capabilities, .+ s CPU)$", output) + " (limit 10)"


CHECKS: list[Check] = [
    ("core.reasons", reasons),
    ("core.decision", decision),
    ("core.export", export),
    ("core.latest_only", latest_only),
    ("core.max_routes", max_routes),
    ("core.random", random_runs),
    ("core.hidden_withdrawal", hidden_withdrawal),
    ("core.planted_bugs", planted_bugs),
    ("core.scale", scale),
]
