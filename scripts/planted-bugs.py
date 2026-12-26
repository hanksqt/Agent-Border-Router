"""Puts each bug of the table in Section 7.3 into its own copy of the core and runs the tests.

    make planted-bugs

A bug is found when the test that the table names fails, and for the reason given here. Bugs 5, 7
and 8 are in the table because random histories never show them, so the random test has to pass.
"""

import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from abr import ROOT
from abr.checks.common import find

RANDOM = ("random test", ["tests/property/test_core_random.py", "-k", "histories", "--seeds=0:100"])
HIDDEN = ("hidden_withdrawal", ["tests/unit/test_core.py", "-k", "hidden_withdrawal"])
LOOP = ("test of the code loop", ["tests/unit/test_checks.py", "-k", "every_check and loop"])
EXPORT = ("export table", ["tests/unit/test_export.py", "-k", "who_hears"])

CHECKS, RIB = "src/abr/core/checks.py", "src/abr/core/rib.py"
AT_RECEIVER = (CHECKS, "if config.domain in domains:", "if False:")
AT_SENDER = (RIB, "domain in best.path or ", "")

# What is wrong, the changes that do it, the test that finds it, and what that test says
BUGS = [
    ("no loop check at sender and receiver", [AT_SENDER, AT_RECEIVER], RANDOM, "example uses ["),
    (
        "a lost session deletes routes without a new choice",
        [(RIB, "self._decide(self._sessions.pop(domain).heard)", "del self._sessions[domain]")],
        RANDOM,
        " has ",
    ),
    (
        "withdrawals are not sent",
        [(RIB, "                return Update(withdrawn=(name,))\n", "                continue\n")],
        RANDOM,
        " follows ",
    ),
    (
        "after a reconnect the neighbor is believed to know everything",
        [
            (RIB, "        self.told: dict[Capability, Route] = {}", "        self.told = told"),
            (
                RIB,
                "def __init__(self, names: Iterable[Capability])",
                "def __init__(self, names, told)",
            ),
            (RIB, "class RoutingCore:\n", "class RoutingCore:\n    known = {}\n\n"),
            (
                RIB,
                "_Session(sorted(self._best, key=str))",
                "_Session(self._best, self.known.setdefault((self, domain), {}))",
            ),
        ],
        RANDOM,
        " has ",
    ),
    (
        "expired routes are kept",
        [(RIB, "if expires(heard.route) < now]", "if False]")],
        HIDDEN,
        "assert 63 <= 62",
    ),
    (
        "longer paths win",
        [(RIB, "len(best.route.path), best.via", "-len(best.route.path), best.via")],
        RANDOM,
        "the routes never settle",
    ),
    ("no loop check at the receiver only", [AT_RECEIVER], LOOP, "(<Reason.LOOP"),
    (
        "routes of a peer are told to providers",
        [
            (
                RIB,
                "        return None  # what a peer or",
                "        roles = neighbors[best.via].role, neighbors[domain].role\n"
                "        if roles == (Role.PEER, Role.CUSTOMER):\n"
                "            return best.route\n"
                "        return None  # what a peer or",
            )
        ],
        EXPORT,
        "== {}",
    ),
]


def error(changes: list[tuple[str, str, str]], selection: list[str]) -> str:
    """What the first failing test says with these changes, or nothing if all pass."""
    with tempfile.TemporaryDirectory() as folder:
        copy = Path(folder)
        for part in ("src", "tests"):
            shutil.copytree(ROOT / part, copy / part)
        shutil.copy(ROOT / "pyproject.toml", copy)
        for name, old, new in changes:
            text = (copy / name).read_text()
            if text.count(old) != 1:
                raise SystemExit(f"{name} has {text.count(old)} times: {old}")
            (copy / name).write_text(text.replace(old, new))
        done = subprocess.run(
            [sys.executable, "-m", "pytest", "-qx", *selection],
            capture_output=True,
            text=True,
            cwd=copy,
            env={**os.environ, "PYTHONPATH": str(copy / "src")},
        )
    if done.returncode == 0:
        return ""
    said = find(r"^E +AssertionError: (seed .+)", done.stdout) or find(r"^E +(.+)", done.stdout)
    return said or done.stdout[-300:] + done.stderr[-300:]


def main() -> int:
    with ThreadPoolExecutor(os.cpu_count()) as pool:
        named = [pool.submit(error, changes, finder[1]) for _, changes, finder, _ in BUGS]
        by_random = {
            what: pool.submit(error, changes, RANDOM[1])
            for what, changes, finder, _ in BUGS
            if finder is not RANDOM
        }
    found = 0
    for number, ((what, _, finder, says), result) in enumerate(zip(BUGS, named, strict=True), 1):
        seen = by_random[what].result() if what in by_random else ""
        good = says in result.result() and not seen
        found += good
        print(f"{'found ' if good else 'MISSED'} {number}. {what}")
        print(f"       {finder[0]}: {result.result()[:120]}")
        if seen:
            print(f"       random test, which should pass: {seen[:120]}")
    print(f"{found} of {len(BUGS)} found")
    return 0 if found == len(BUGS) else 1


if __name__ == "__main__":
    sys.exit(main())
