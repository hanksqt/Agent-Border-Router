"""Agent-Border-Router: a border router for AI agents that speaks ABRP."""

from pathlib import Path

VERSION = "0.1.0"  # as in pyproject.toml
ROOT = Path(__file__).resolve().parents[2]
RUNS = ROOT / "runs"


class LabNotReady(RuntimeError):
    """The lab is not running, or a part of it is missing (check exit code 2)."""
