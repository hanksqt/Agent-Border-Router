"""Reads fields from octets in network byte order."""

from __future__ import annotations


class Truncated(ValueError):
    """The octets end before the field does."""


class Reader:
    def __init__(self, octets: bytes) -> None:
        self._octets = octets
        self._at = 0

    def take(self, count: int) -> bytes:
        end = self._at + count
        if end > len(self._octets):
            raise Truncated(f"need {count} octets, {len(self._octets) - self._at} left")
        field = self._octets[self._at : end]
        self._at = end
        return field

    def u8(self) -> int:
        return self.take(1)[0]

    def u16(self) -> int:
        return int.from_bytes(self.take(2))

    def u64(self) -> int:
        return int.from_bytes(self.take(8))

    def lp8(self) -> bytes:
        """A field with one length octet in front."""
        return self.take(self.u8())

    def rest(self) -> bytes:
        return self.take(len(self._octets) - self._at)

    def done(self) -> bool:
        return self._at == len(self._octets)


def lp8(field: bytes) -> bytes:
    """One length octet, then the field."""
    if len(field) > 255:
        raise ValueError(f"{len(field)} octets do not fit behind one length octet")
    return bytes([len(field)]) + field
