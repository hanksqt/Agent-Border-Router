"""python -m abr.checks pN runs one phase, all runs every phase built so far.

Copied from AI-Fabric-Bench src/afb/checks/__main__.py, commit
54ef2acc6c57a3494bf5d381529ec55e97ee44b0. Changed: the package name, no `ci` target, and
`all` starts a process for each phase.
"""

from __future__ import annotations

import importlib
import subprocess
import sys
from pathlib import Path

from abr.checks.report import run_checks


def phases() -> list[str]:
    names = [p.stem for p in Path(__file__).parent.glob("p[0-9]*.py")]
    return sorted(names, key=lambda n: int(n[1:]))


def main(argv: list[str]) -> int:
    if len(argv) != 1 or argv[0] not in [*phases(), "all"]:
        print(f"usage: python -m abr.checks {{{'|'.join(phases())}|all}}", file=sys.stderr)
        return 64
    if argv[0] == "all":  # what a phase has started ends with its process, and before the next one
        each = [[sys.executable, "-m", "abr.checks", phase] for phase in phases()]
        return max(abs(subprocess.run(command).returncode) for command in each)
    return run_checks(argv[0], importlib.import_module(f"abr.checks.{argv[0]}").CHECKS)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
