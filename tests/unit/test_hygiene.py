"""The repo is public: nothing private may ever be tracked."""

import re
import subprocess
from pathlib import Path, PurePath

import pytest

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
