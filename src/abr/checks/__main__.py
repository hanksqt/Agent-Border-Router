"""python -m abr.checks pN runs one phase, all is the last one, which runs every other.

Copied from AI-Fabric-Bench src/afb/checks/__main__.py, commit
54ef2acc6c57a3494bf5d381529ec55e97ee44b0. Changed: the package name, no `ci` target, and
`all`.
"""

from __future__ import annotations

import importlib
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
    phase = phases()[-1] if argv[0] == "all" else argv[0]
    return run_checks(phase, importlib.import_module(f"abr.checks.{phase}").CHECKS)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
