"""Files with one JSON object per line, for what must still be known after a crash."""

from __future__ import annotations

import errno
import json
import os
from collections.abc import Iterable, Iterator
from contextlib import suppress
from pathlib import Path
from typing import Any


def write(file: Path, entries: Iterable[object], mode: str = "ab") -> int:
    """Adds a line for each, and says how many. Raises OSError if one of them is not in the file."""
    # The line break comes first, so that a line that broke off cannot spoil the next one.
    # shortcut: no fsync, so a power cut can cost the last lines. Add it if hosts lose power.
    lines = [b"\n" + json.dumps(entry).encode() for entry in entries]
    data = b"".join(lines)
    with open(file, mode, buffering=0, opener=lambda name, flags: os.open(name, flags, 0o600)) as f:
        if f.write(data) != len(data):
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC), str(file))
    return len(lines)


def read(file: Path) -> Iterator[Any]:
    """Every line that is whole."""
    if file.exists():
        for line in file.read_bytes().splitlines():
            with suppress(ValueError, RecursionError):
                yield json.loads(line)
