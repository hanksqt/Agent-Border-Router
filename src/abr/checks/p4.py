"""Phase 4: the design, checked by TLC. `python -m abr.checks.p4` runs only the quick models."""

from __future__ import annotations

import re
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable

from abr import ROOT
from abr.checks.common import find
from abr.checks.report import Check, run_checks

HOLDS, INVARIANT_BROKEN, TEMPORAL_BROKEN = 0, 12, 13  # TLC's exit codes. All others are errors


def tlc(config: str, workers: str) -> tuple[int, str, str]:
    """What TLC says about one configuration: exit code, the property it broke, all output."""
    module = "PolicyGadget" if config.startswith("gadget") else "MC"
    java = ["java", "-XX:+UseParallelGC", "-Xmx4g", "-cp", str(ROOT / "vendor/tla2tools.jar")]
    options = ["-workers", workers, "-noGenerateSpecTE", "-config", f"{config}.cfg"]
    states = ROOT / "tla/states"
    states.mkdir(exist_ok=True)
    # A folder for each run, because -cleanup also deletes the files of a run that is still going
    with tempfile.TemporaryDirectory(dir=states) as folder:
        done = subprocess.run(
            [*java, "tlc2.TLC", *options, "-metadir", folder, module],
            capture_output=True,
            text=True,
            cwd=ROOT / "tla",
        )
    output = done.stdout + done.stderr
    broken = r"^Error: (?:Invariant|Temporal property) (\w+) (?:is|was) violated"
    return done.returncode, find(broken, output), output


def surprise(code: int, output: str) -> tuple[bool, str]:
    return False, f"TLC exit code {code}, {find(r'^(Error: .+)', output) or 'no error found'}"


def holds(config: str, word: str = "holds") -> Callable[[], tuple[bool, str]]:
    def check() -> tuple[bool, str]:
        began = time.monotonic()
        code, _, output = tlc(config, "auto")
        summary = r"^\d+ states generated, (\d+) distinct states found, 0 states left on queue\.$"
        states = find(summary, output)
        if code != HOLDS or not states:
            return surprise(code, output)
        return True, f"{word}, {int(states):,} states, {time.monotonic() - began:.0f} s"

    return check


def breaks(config: str, name: str, path: str = "") -> Callable[[], tuple[bool, str]]:
    def check() -> tuple[bool, str]:
        code, broken, output = tlc(config, "1")  # One worker finds the same story every time
        if (code, broken) != (INVARIANT_BROKEN, name):
            return surprise(code, output)
        fooled = re.findall(r"^/\\ fooled = \{(?:<<(.*)>>)?\}$", output, re.M)[-1]
        found = fooled.replace('"', "")
        if found != path:
            return False, f"{name} violated with path {found}, expected path {path}"
        return True, f"{name} violated as expected{f', path {path}' if path else ''}"

    return check


def circles() -> tuple[bool, str]:
    code, broken, output = tlc("gadget_free", "1")
    if (code, broken) != (TEMPORAL_BROKEN, "Converges") or "\nBack to state " not in output:
        return surprise(code, output)
    return True, "Converges violated as expected, endless loop found"


CHECKS: list[Check] = [
    ("tla.honest", holds("honest")),
    ("tla.flat", holds("flat")),
    ("tla.attack", holds("attack")),
    ("tla.rogue", holds("rogue")),
    ("tla.gadget_bound", holds("gadget_bound", "settles")),
    ("tla.flat_noloop", breaks("flat_noloop", "LoopFreePaths")),
    ("tla.rogue_off", breaks("rogue_off", "NoTrafficToRogue", "rogue")),
    ("tla.rogue_origin", breaks("rogue_origin", "NoTrafficToRogue", "east, rogue")),
    ("tla.rogue_noleak", breaks("rogue_noleak", "NoTrafficToRogue", "east, hub, rogue")),
    ("tla.gadget_free", circles),
]

if __name__ == "__main__":
    slow = ("tla.attack", "tla.rogue")
    sys.exit(run_checks("tla", [check for check in CHECKS if check[0] not in slow]))
