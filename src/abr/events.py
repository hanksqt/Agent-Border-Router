"""The event log: one JSON object per line (Section 4.13)."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import TextIO


class EventLog:
    def __init__(self, domain: str, stream: TextIO, clock: Callable[[], float] = time.time) -> None:
        self._domain = domain
        self._stream = stream
        self._clock = clock

    def write(self, ev: str, **fields: object) -> None:
        event = {"t": round(self._clock(), 4), "ev": ev, "domain": self._domain, **fields}
        self._stream.write(json.dumps(event, default=str) + "\n")
        self._stream.flush()
