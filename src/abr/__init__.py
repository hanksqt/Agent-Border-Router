"""Agent-Border-Router: a border router for AI agents that speaks ABRP."""

import os
from pathlib import Path

VERSION = "0.1.0"  # as in pyproject.toml
ROOT = Path(__file__).resolve().parents[2]
RUNS = ROOT / "runs"


class LabNotReady(RuntimeError):
    """The lab is not running, or a part of it is missing (check exit code 2)."""


def in_the_lab() -> bool:
    """Whatever makes a gateway weaker on purpose, or lets it attack others, asks this first."""
    return os.environ.get("ABR_LAB") == "1"
