"""The four ABRP messages and what they carry (Sections 3.5 to 3.8)."""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum

from abr.names import Capability

MAX_HOPS = 16
SAFE = 0x01  # flag in ORIGIN


class MessageType(IntEnum):
    OPEN = 1
    UPDATE = 2
    NOTIFICATION = 3
    KEEPALIVE = 4


class Role(IntEnum):
    """What the sender is to the receiver."""

    PROVIDER = 0
    CUSTOMER = 3
    PEER = 4


class Direction(IntEnum):
    """Where a hop sent the route."""

    UP = 0
    LATERAL = 1
    DOWN = 2


@dataclass(frozen=True, slots=True)
class Open:
    hold_time: int  # seconds
    role: int  # a Role, or a number we do not know
    boot_id: bytes  # 8 octets
    domain: str
    software: str = ""  # for display only


@dataclass(frozen=True, slots=True)
class Origin:
    """Written by the origin. Passed on unchanged, also the bits we do not know."""

    issued: int  # milliseconds since 1970
    lifetime: int  # seconds
    flags: int
    card_digest: bytes  # 32 octets
    reserved: int = 0

    @property
    def safe(self) -> bool:
        return bool(self.flags & SAFE)


@dataclass(frozen=True, slots=True)
class Hop:
    domain: str
    direction: int  # a Direction
    key_id: bytes  # 8 octets
    signature: bytes  # 64 octets


@dataclass(frozen=True, slots=True)
class Route:
    capability: Capability
    origin: Origin
    path: tuple[Hop, ...]  # in the order the route traveled, origin first
    grant: bytes


@dataclass(frozen=True, slots=True)
class Update:
    """Withdraws any number of capabilities and announces at most one. Neither is End-of-RIB."""

    withdrawn: tuple[Capability, ...] = ()
    route: Route | None = None


@dataclass(frozen=True, slots=True)
class Notification:
    code: int
    subcode: int
    text: str = ""


@dataclass(frozen=True, slots=True)
class Keepalive:
    pass


type Message = Open | Update | Notification | Keepalive
