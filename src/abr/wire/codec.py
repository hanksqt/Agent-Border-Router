"""Messages to octets and back (Sections 3.4 to 3.8), with the two reactions of Section 3.18."""

from __future__ import annotations

from abr.names import Capability, NameSyntaxError, check_domain
from abr.wire.buffer import Reader, Truncated, lp8
from abr.wire.messages import (
    MAX_HOPS,
    Direction,
    Hop,
    Keepalive,
    Message,
    MessageType,
    Notification,
    Open,
    Origin,
    Route,
    Update,
)

MAGIC = 0x4142
VERSION = 1
HEADER_OCTETS = 8
MAX_OCTETS = 16384
MAX_TEXT = 200
MIN_LIFETIME = 10
MAX_LIFETIME = 3600

CRITICAL = 0x80
ORIGIN = 1
PATH = 2
GRANT = 3
KNOWN = {ORIGIN: "ORIGIN", PATH: "PATH", GRANT: "GRANT"}

SOFTWARE = 1  # OPEN parameter


class WireError(Exception):
    """The session cannot go on. Code and subcode go into the NOTIFICATION."""

    def __init__(self, code: int, subcode: int, text: str) -> None:
        super().__init__(f"{code}/{subcode} {text}")
        self.code = code
        self.subcode = subcode
        self.text = text


class UnusableRoute(Exception):
    """The route cannot be used, but the session can. It counts as a withdrawal (RFC 7606).

    `capability` is None when the announced name itself is broken. `withdrawn` has the valid
    names that the same message withdraws.
    """

    def __init__(
        self,
        capability: Capability | None,
        withdrawn: tuple[Capability, ...],
        why: str,
        *,
        bad_name: bool = False,
    ) -> None:
        super().__init__(why)
        self.capability = capability
        self.withdrawn = withdrawn
        self.why = why
        self.bad_name = bad_name


def encode(message: Message) -> bytes:
    match message:
        case Open():
            kind, body = MessageType.OPEN, _open_octets(message)
        case Update():
            kind, body = MessageType.UPDATE, _update_octets(message)
        case Notification():
            text = message.text.encode()[:MAX_TEXT].decode(errors="ignore").encode()
            kind, body = MessageType.NOTIFICATION, bytes([message.code, message.subcode]) + text
        case Keepalive():
            kind, body = MessageType.KEEPALIVE, b""
    length = HEADER_OCTETS + len(body)
    if length > MAX_OCTETS:
        raise ValueError(f"a message has at most {MAX_OCTETS} octets, not {length}")
    return MAGIC.to_bytes(2) + bytes([VERSION, kind]) + length.to_bytes(2) + bytes(2) + body


def decode_header(header: bytes) -> tuple[MessageType, int]:
    """Type and length of the whole message. Raises WireError 1/x."""
    reader = Reader(header)
    magic, version, kind, length = reader.u16(), reader.u8(), reader.u8(), reader.u16()
    if magic != MAGIC:
        raise WireError(1, 1, f"bad magic {magic:#06x}")
    if version != VERSION:
        raise WireError(1, 2, f"unsupported version {version}")
    if not HEADER_OCTETS <= length <= MAX_OCTETS:
        raise WireError(1, 3, f"bad length {length}")
    if kind not in MessageType:
        raise WireError(1, 4, f"unknown type {kind}")
    if kind == MessageType.KEEPALIVE and length != HEADER_OCTETS:
        raise WireError(1, 3, f"bad length {length} for a KEEPALIVE")
    return MessageType(kind), length


def decode_body(kind: MessageType, body: bytes) -> Message:
    """Everything behind the header. Raises WireError or UnusableRoute, and nothing else."""
    match kind:
        case MessageType.OPEN:
            return _open(body)
        case MessageType.UPDATE:
            return _update(body)
        case MessageType.NOTIFICATION:
            if len(body) < 2:
                raise WireError(1, 3, "a NOTIFICATION has at least 10 octets")
            return Notification(body[0], body[1], body[2:].decode(errors="replace"))
        case MessageType.KEEPALIVE:
            return Keepalive()


def decode(octets: bytes) -> Message:
    """One whole message."""
    if len(octets) < HEADER_OCTETS:
        raise WireError(1, 3, f"{len(octets)} octets are less than a header")
    kind, length = decode_header(octets[:HEADER_OCTETS])
    if length != len(octets):
        raise WireError(1, 3, f"length field says {length}, but there are {len(octets)} octets")
    return decode_body(kind, octets[HEADER_OCTETS:])


def origin_octets(origin: Origin) -> bytes:
    """The ORIGIN value. The signatures cover it, too."""
    return (
        origin.issued.to_bytes(8)
        + origin.lifetime.to_bytes(2)
        + bytes([origin.flags, origin.reserved])
        + origin.card_digest
    )


def _open_octets(message: Open) -> bytes:
    software = lp8(message.software.encode())
    parameters = bytes([SOFTWARE]) + software if message.software else b""
    return (
        message.hold_time.to_bytes(2)
        + bytes([message.role, 0])
        + message.boot_id
        + lp8(message.domain.encode())
        + len(parameters).to_bytes(2)
        + parameters
    )


def _open(body: bytes) -> Open:
    reader = Reader(body)
    software = ""
    try:
        hold_time, role, _ = reader.u16(), reader.u8(), reader.u8()
        boot_id, domain = reader.take(8), _domain(reader.lp8())
        parameters = Reader(reader.take(reader.u16()))
        while not parameters.done():
            kind, value = parameters.u8(), parameters.lp8()
            if kind == SOFTWARE:
                software = value.decode(errors="replace")
    except ValueError as error:
        raise WireError(2, 1, str(error)) from None
    if not reader.done():
        raise WireError(2, 1, "octets left over after the parameters")
    return Open(hold_time, role, boot_id, domain, software)


def _update_octets(update: Update) -> bytes:
    withdrawn = b"".join(lp8(str(name).encode()) for name in update.withdrawn)
    body = len(withdrawn).to_bytes(2) + withdrawn
    route = update.route
    if route is None:
        return body + b"\0"
    path = bytes([len(route.path)]) + b"".join(
        lp8(hop.domain.encode()) + bytes([hop.direction]) + hop.key_id + hop.signature
        for hop in route.path
    )
    attributes = ((ORIGIN, origin_octets(route.origin)), (PATH, path), (GRANT, route.grant))
    return (
        body
        + lp8(str(route.capability).encode())
        + b"".join(
            bytes([CRITICAL, kind]) + len(value).to_bytes(2) + value for kind, value in attributes
        )
    )


def _update(body: bytes) -> Update:
    reader = Reader(body)
    names = []
    try:
        listed = Reader(reader.take(reader.u16()))
        while not listed.done():
            names.append(listed.lp8())
        announced, attributes = reader.lp8(), reader.rest()
    except Truncated as error:
        raise WireError(3, 1, str(error)) from None
    if attributes and not announced:
        raise WireError(3, 1, "attributes without a capability")

    withdrawn: list[Capability] = []
    capability, bad_name = None, ""
    for octets in names:
        try:
            withdrawn.append(_capability(octets))
        except NameSyntaxError as error:
            bad_name = str(error)
    if announced:
        try:
            capability = _capability(announced)
        except NameSyntaxError as error:
            bad_name = str(error)
    if bad_name:
        raise UnusableRoute(capability, tuple(withdrawn), bad_name, bad_name=True)
    if capability is None:
        return Update(tuple(withdrawn))
    try:
        return Update(tuple(withdrawn), _route(capability, attributes))
    except ValueError as error:
        raise UnusableRoute(
            capability,
            tuple(withdrawn),
            str(error),
            bad_name=isinstance(error, NameSyntaxError),
        ) from None


def _route(capability: Capability, octets: bytes) -> Route:
    reader = Reader(octets)
    values: dict[int, bytes] = {}
    while not reader.done():
        flags, kind, value = reader.u8(), reader.u8(), reader.take(reader.u16())
        if kind in KNOWN:
            if kind in values:
                raise ValueError(f"{KNOWN[kind]} appears twice")
            values[kind] = value
        elif flags & CRITICAL:
            raise ValueError(f"unknown critical attribute {kind}")
    missing = [name for kind, name in KNOWN.items() if kind not in values]
    if missing:
        raise ValueError(f"{' and '.join(missing)} missing")
    return Route(capability, _origin(values[ORIGIN]), _path(values[PATH]), values[GRANT])


def _origin(value: bytes) -> Origin:
    reader = Reader(value)
    issued, lifetime, flags, reserved = reader.u64(), reader.u16(), reader.u8(), reader.u8()
    digest = reader.take(32)
    if not reader.done():
        raise ValueError("ORIGIN is too long")
    if not MIN_LIFETIME <= lifetime <= MAX_LIFETIME:
        raise ValueError(f"lifetime {lifetime} s is out of range")
    return Origin(issued, lifetime, flags, digest, reserved)


def _path(value: bytes) -> tuple[Hop, ...]:
    reader = Reader(value)
    count = reader.u8()
    if not 1 <= count <= MAX_HOPS:
        raise ValueError(f"a path has 1 to {MAX_HOPS} hops, not {count}")
    hops = []
    for _ in range(count):
        domain, direction = _domain(reader.lp8()), reader.u8()
        if direction not in Direction:
            raise ValueError(f"unknown direction {direction}")
        hops.append(Hop(domain, direction, reader.take(8), reader.take(64)))
    if not reader.done():
        raise ValueError("PATH is too long")
    return tuple(hops)


def _domain(octets: bytes) -> str:
    return check_domain(_ascii(octets))


def _capability(octets: bytes) -> Capability:
    return Capability.parse(_ascii(octets))


def _ascii(octets: bytes) -> str:
    try:
        return octets.decode("ascii")
    except UnicodeDecodeError:
        raise NameSyntaxError(f"not ASCII: {octets!r}") from None
