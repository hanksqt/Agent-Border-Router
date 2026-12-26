"""Who a task or a context belongs to, and which domain has it (Section 3.21)."""

from __future__ import annotations

import errno
import json
import os
from collections.abc import Iterable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

from abr.names import Capability


@dataclass(frozen=True, slots=True)
class Owner:
    who: str  # lan/<client> at the first gateway, wan/<domain of the client> at the origin
    origin: str
    name: Capability  # as the origin announces it


class Owners:
    """The memory of one gateway: a file with one line per entry, read again at the start.

    An id belongs to one caller. That caller can use a context id for several capabilities, so it
    has one entry per announced name.
    """

    def __init__(self, file: Path, size: int = 10_000) -> None:
        self._path = file
        self._size = size
        self._known: dict[tuple[str, str], dict[Capability, Owner]] = {}  # the oldest come first
        self.forgetful = False  # an id had to go for lack of room, so an unknown one proves nothing
        file.parent.mkdir(parents=True, exist_ok=True)
        if file.exists():
            for line in file.read_bytes().splitlines():
                self._read(line)
        self._write_again()

    def find(self, kind: str, id: str, who: str, capability: Capability) -> Owner | None:
        """The entry this caller has for this id, if it was made at this capability."""
        entries = self._known.get((kind, id), {})
        for name in capability.shorter_names():
            if name in entries and entries[name].who == who:
                return entries[name]
        return None

    def foreign(self, kind: str, id: str, who: str) -> bool:
        return any(entry.who != who for entry in self._known.get((kind, id), {}).values())

    def remember(self, kind: str, id: str, who: str, origin: str, name: Capability) -> Owner | None:
        """Add an entry, or replace the one with the same name. None if the id is somebody else's.

        Raises OSError if the file cannot be written. Then only this process knows the entry.
        """
        if self.foreign(kind, id, who):
            return None
        entry = Owner(who, origin, name)
        self._keep(kind, id, entry)
        self._append([_line(kind, id, entry)])
        return entry

    def forget(self, kind: str, id: str, entry: Owner) -> None:
        """Remove this very entry. If another request has used the id since, there is a new one."""
        if self._known.get((kind, id), {}).get(entry.name) is entry:
            self._remove(kind, id, entry.name)
            self._append([{"kind": kind, "id": id, "name": str(entry.name), "gone": True}])

    def _keep(self, kind: str, id: str, entry: Owner) -> None:
        entries = self._known.pop((kind, id), {})
        self._known[kind, id] = {**entries, entry.name: entry}
        if len(self._known) > self._size:
            del self._known[next(iter(self._known))]
            self.forgetful = True

    def _remove(self, kind: str, id: str, name: Capability) -> None:
        entries = self._known.get((kind, id), {})
        entries.pop(name, None)
        if not entries:
            self._known.pop((kind, id), None)

    def _read(self, line: bytes) -> None:
        # Nobody relied on a line that broke off: the request was not sent
        with suppress(ValueError, KeyError, TypeError, RecursionError):
            entry = json.loads(line)
            if "forgetful" in entry:
                self.forgetful = True
                return
            name = Capability.parse(entry["name"])
            if "gone" in entry:
                self._remove(entry["kind"], entry["id"], name)
            else:
                self._keep(entry["kind"], entry["id"], Owner(entry["who"], entry["origin"], name))

    def _append(self, entries: Iterable[dict[str, object]]) -> None:
        self._lines += _write(self._path, "ab", entries)
        if self._lines > self._enough:
            self._write_again()

    def _write_again(self) -> None:
        """Only what is still true. A reader finds the old file or the new one, never a half."""
        entries: list[dict[str, object]] = [{"forgetful": True}] if self.forgetful else []
        for (kind, id), names in self._known.items():
            entries += [_line(kind, id, entry) for entry in names.values()]
        new = self._path.with_suffix(".new")
        self._lines = _write(new, "wb", entries)
        new.replace(self._path)
        self._enough = 2 * self._lines + self._size


def _line(kind: str, id: str, entry: Owner) -> dict[str, object]:
    return {
        "kind": kind,
        "id": id,
        "who": entry.who,
        "origin": entry.origin,
        "name": str(entry.name),
    }


def _write(path: Path, mode: str, entries: Iterable[dict[str, object]]) -> int:
    # The line break comes first, so that a line that broke off cannot spoil the next one.
    # shortcut: no fsync, so a power cut can cost the last lines. Add it if hosts lose power.
    lines = [b"\n" + json.dumps(entry).encode() for entry in entries]
    data = b"".join(lines)
    with open(path, mode, buffering=0, opener=lambda name, flags: os.open(name, flags, 0o600)) as f:
        if f.write(data) != len(data):
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC), str(path))
    return len(lines)
