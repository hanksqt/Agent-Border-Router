"""The signatures on the path (Section 3.9), checks 16 to 18, and the shape of a clean path."""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from dataclasses import replace
from hashlib import sha256

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from abr.core.reasons import Reason
from abr.crypto.keys import KeyStore, key_id, public_bytes
from abr.wire.buffer import lp8
from abr.wire.codec import origin_octets
from abr.wire.messages import Direction, Hop, Route


def base(route: Route) -> bytes:
    """What the origin fixes for the whole way: name, ORIGIN and grant."""
    return sha256(
        b"ABRP-ROUTE-V1\0"
        + lp8(str(route.capability).encode())
        + origin_octets(route.origin)
        + sha256(route.grant).digest()
    ).digest()


def digests(route: Route, target: str) -> Iterator[bytes]:
    """T(1), T(2) and so on: what each hop signed if the last one sent the route to `target`."""
    digest, before = base(route), b""
    targets = [*(hop.domain for hop in route.path), target][1:]
    for hop, to in zip(route.path, targets, strict=True):
        digest = _digest(digest, hop.domain, hop.direction, to, hop.key_id, before)
        before = hop.signature
        yield digest


def extend(
    private: Ed25519PrivateKey, route: Route, me: str, direction: Direction, target: str
) -> Route:
    """The route with our own hop at the end, signed for `target` and nobody else."""
    previous = [base(route), *digests(route, me)][-1]
    before = route.path[-1].signature if route.path else b""
    signer = key_id(public_bytes(private))
    signature = private.sign(_digest(previous, me, direction, target, signer, before))
    return replace(route, path=(*route.path, Hop(me, direction, signer, signature)))


def check(route: Route, me: str, keys: KeyStore) -> tuple[Reason, str] | None:
    """Checks 16 to 18 of Section 3.13, each over the whole path, with the domain at fault."""
    public, faults = [], []
    for hop in route.path:
        key = keys.domain_key(hop.domain, hop.key_id)
        if isinstance(key, Reason):
            faults.append((key, hop.domain))
        else:
            public.append(key)
    if faults:
        return min(faults, key=lambda fault: fault[0] is not Reason.NO_KEY)
    for hop, key, digest in zip(route.path, public, digests(route, me), strict=True):
        try:
            key.verify(hop.signature, digest)
        except InvalidSignature:
            return Reason.BAD_HOP_SIGNATURE, hop.domain
    return None


def is_valley_free(path: Sequence[Hop]) -> bool:
    """Any number of hops up, then at most one sideways, then only down (Section 2.5)."""
    return re.fullmatch("0*1?2*", "".join(str(int(hop.direction)) for hop in path)) is not None


def _digest(
    previous: bytes, domain: str, direction: int, target: str, key: bytes, signature: bytes
) -> bytes:
    return sha256(
        b"ABRP-HOP-V1\0"
        + previous
        + lp8(domain.encode())
        + bytes([direction])
        + lp8(target.encode())
        + key
        + signature
    ).digest()
