"""What more than one phase check needs: running commands, running tests, asking CI."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from typing import Any

from abr import ROOT


def sh(*argv: str) -> str:
    """Output of a command, or an empty string when it is missing or fails."""
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=60, cwd=ROOT)
    except FileNotFoundError:
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def find(pattern: str, text: str) -> str:
    match = re.search(pattern, text, re.M)
    return match.group(1) if match else ""


def passed(*selection: str) -> int:
    """How many of the selected tests passed. Raises if one failed, was skipped or none ran."""
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", *selection], capture_output=True, text=True, cwd=ROOT
    )
    last = done.stdout.strip().splitlines()[-1] if done.stdout.strip() else done.stderr.strip()
    count = find(r"^(\d+) passed in ", last)
    if done.returncode != 0 or not count:
        raise AssertionError(f"pytest {' '.join(selection)}: {last}")
    return int(count)


def ci_run(limit: float = 1500) -> dict[str, Any]:
    """The finished CI run of the commit that main has on GitHub, with its jobs."""
    head = sh("git", "ls-remote", "origin", "refs/heads/main")[:40]
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        runs = json.loads(
            sh(
                *("gh", "run", "list", "--branch", "main", "--workflow", "ci", "--limit", "1"),
                *("--json", "databaseId,headSha,status"),
            )
            or "[]"
        )
        if runs and runs[0]["headSha"] == head and runs[0]["status"] == "completed":
            fields = "conclusion,headSha,jobs"
            run: dict[str, Any] = json.loads(
                sh("gh", "run", "view", str(runs[0]["databaseId"]), "--json", fields)
            )
            return run
        time.sleep(10)
    raise TimeoutError(f"no finished CI run for {head[:7]} on main after {limit:.0f} s")
