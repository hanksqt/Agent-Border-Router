"""What more than one phase check needs: running commands, running tests, asking CI."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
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


_PASSED = r"^(\d+) passed(?:, \d+ deselected)? in "


def pytest(*selection: str) -> str:
    """The output of the selected tests. Raises if one failed, was skipped or none ran."""
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", *selection], capture_output=True, text=True, cwd=ROOT
    )
    if done.returncode != 0 or not find(_PASSED, done.stdout):
        last = (done.stdout.strip() or done.stderr.strip()).splitlines()[-1]
        failed = find(r"^(?:FAILED|ERROR) (.+)", done.stdout)
        raise AssertionError(failed or f"pytest {' '.join(selection)}: {last}")
    return done.stdout


def passed(*selection: str) -> int:
    """How many of the selected tests passed."""
    return int(find(_PASSED, pytest(*selection)))


def side_by_side(*selection: str) -> dict[str, str | AssertionError]:
    """Runs every selected test in a process of its own, eight at a time, because they mostly wait.

    Gives what each test printed, or how it failed.
    """
    listed = sh(sys.executable, "-m", "pytest", "--collect-only", "-q", *selection)
    nodes = [line for line in listed.splitlines() if "::" in line]

    def run(node: str) -> str | AssertionError:
        try:
            return pytest("-rP", *selection[:-1], node)
        except AssertionError as error:
            return error

    with ThreadPoolExecutor(8) as pool:
        return dict(zip(nodes, pool.map(run, nodes), strict=True))


PROBLEMS = "abrp.malformed || _ws.malformed || _ws.lua.error"  # a TShark filter


def tshark(capture: Path, *argv: str) -> str:
    """What TShark prints for a capture, with our dissector and without the user's settings.

    It works on copies in a temporary folder: AppArmor on Ubuntu 26.04 keeps it out of others.
    """
    with tempfile.TemporaryDirectory() as folder:
        script = shutil.copy(ROOT / "wireshark/abrp.lua", folder)
        packets = shutil.copy(capture, folder)
        done = subprocess.run(
            ["tshark", "-X", f"lua_script:{script}", "-r", packets, *argv],
            capture_output=True,
            text=True,
            env={**os.environ, "HOME": folder, "WIRESHARK_CONFIG_DIR": folder},
        )
    if done.returncode != 0 or "lua" in done.stderr.lower():  # a broken script is no error to it
        raise AssertionError(f"tshark: {done.stderr.strip()[:500]}")
    return done.stdout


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
