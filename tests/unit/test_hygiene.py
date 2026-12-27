"""Nothing private is ever tracked, because the repo is public. And the core stays pure."""

import ast
import re
import subprocess
import tomllib
from ipaddress import ip_address
from pathlib import Path, PurePath

import pytest

from abr import VERSION

ROOT = Path(__file__).parents[2]
FOLDERS = {".claude", ".secrets", "build", "run", "runs", "vendor"}

# Put together at run time, so that this file does not find itself
SECRETS = re.compile(
    b"|".join((b"-----BEGIN (?:[A-Z0-9]+ )*" + b"PRIVATE KEY-----", b"sk-" + b"ant-[\\w-]{20}"))
)


def tracked():
    done = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True)
    return [PurePath(name) for name in done.stdout.decode().split("\0") if name]


def is_private(path):
    return path.name == "CLAUDE.md" or path.parts[0] in FOLDERS or path.suffix in {".key", ".pem"}


@pytest.mark.parametrize(
    "name", ["CLAUDE.md", "docs/CLAUDE.md", ".secrets/x", "run/lab/x", "runs/x", "a.pem", "b/c.key"]
)
def test_private_names_are_recognized(name):
    assert is_private(PurePath(name))


@pytest.mark.parametrize("name", ["src/abr/crypto/keys.py", "docs/runbook.md", "lab/run/x"])
def test_ordinary_names_are_not(name):
    assert not is_private(PurePath(name))


def test_no_private_or_generated_file_is_tracked():
    files = tracked()
    assert PurePath("PROJECT_SPEC.md") in files
    assert [str(path) for path in files if is_private(path)] == []


def test_no_tracked_file_contains_a_private_key_or_an_api_key():
    assert SECRETS.search(b"-----BEGIN EC " + b"PRIVATE KEY-----")
    found = [
        str(p)
        for p in tracked()
        if (ROOT / p).is_file() and SECRETS.search((ROOT / p).read_bytes())
    ]
    assert found == []


ADDRESS = re.compile(r"(?<![\w.-])\d{1,3}(?:\.\d{1,3}){3}(?![\w-]|\.\d)")


def test_no_tracked_file_names_a_real_address():
    """Only private ones, loopback and those for documentation. 3.0.5.0 is a version of WSL."""
    assert ip_address(*ADDRESS.findall("ask 8.8.8" + ".8.")).is_global
    found = {
        (str(path), address)
        for path in tracked()
        if (ROOT / path).is_file()
        for address in ADDRESS.findall((ROOT / path).read_text(errors="ignore"))
        if address != "3.0.5.0" and ip_address(address).is_global
    }
    assert found == set()


PURE = [*(ROOT / "src/abr/core").glob("*.py"), ROOT / "src/abr/session/fsm.py"]


@pytest.mark.parametrize("file", PURE, ids=lambda file: file.name)
def test_the_core_and_the_state_machine_know_no_sockets_and_no_clock(file):
    imported = set()
    for node in ast.walk(ast.parse(file.read_text())):
        if isinstance(node, ast.Import):
            imported |= {name.name.partition(".")[0] for name in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module.partition(".")[0])
    assert imported & {"asyncio", "socket", "ssl", "time", "datetime", "httpx", "uvicorn"} == set()


def test_a_gateway_names_the_version_of_the_package():
    """It cannot ask the package itself: in the containers only the source code is there."""
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    assert VERSION == project["version"]
