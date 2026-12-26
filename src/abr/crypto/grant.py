"""Grants: a namespace holder signs who may announce which capability (Sections 3.10 and 3.13)."""

from __future__ import annotations

from dataclasses import dataclass

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from abr.core.reasons import Reason
from abr.crypto.keys import KeyStore, key_id, public_bytes
from abr.names import Capability, check_domain
from abr.wire.buffer import Reader, lp8

VERSION = 1
ED25519 = 1
SIGNATURE_OCTETS = 64
_CONTEXT = b"ABRP-GRANT-V1\0"


@dataclass(frozen=True, slots=True)
class Grant:
    serial: int
    not_before: int  # seconds since 1970, like not_after
    not_after: int
    namespace: str
    prefix: str  # empty: the whole namespace
    max_extra: int  # labels a name may have beyond the prefix
    origin: str
    key_id: bytes = b""  # filled in by issue and parse

    def __post_init__(self) -> None:
        if self.prefix:
            Capability.parse(f"{self.namespace}/{self.prefix}")
        else:
            check_domain(self.namespace)
        check_domain(self.origin)


def issue(private: Ed25519PrivateKey, grant: Grant) -> bytes:
    if grant.not_before > grant.not_after:
        raise ValueError("the grant ends before it begins")
    try:
        body = b"".join(
            (
                bytes([VERSION, ED25519]),
                key_id(public_bytes(private)),
                grant.serial.to_bytes(8),
                grant.not_before.to_bytes(8),
                grant.not_after.to_bytes(8),
                lp8(grant.namespace.encode()),
                lp8(grant.prefix.encode()),
                grant.max_extra.to_bytes(1),
                lp8(grant.origin.encode()),
            )
        )
    except OverflowError as error:
        raise ValueError(f"a number does not fit into its field: {error}") from error
    return body + private.sign(_CONTEXT + body)


def parse(blob: bytes) -> Grant:
    """Read a grant without judging it. Raises ValueError if it is malformed."""
    reader = Reader(blob)
    version, algorithm = reader.u8(), reader.u8()
    if (version, algorithm) != (VERSION, ED25519):
        raise ValueError(f"unknown grant version {version} or algorithm {algorithm}")
    signer = reader.take(8)
    grant = Grant(
        serial=reader.u64(),
        not_before=reader.u64(),
        not_after=reader.u64(),
        namespace=reader.lp8().decode("ascii"),
        prefix=reader.lp8().decode("ascii"),
        max_extra=reader.u8(),
        origin=reader.lp8().decode("ascii"),
        key_id=signer,
    )
    reader.take(SIGNATURE_OCTETS)
    if not reader.done():
        raise ValueError("octets left over after the signature")
    return grant


def check(
    blob: bytes, capability: Capability, origin: str, keys: KeyStore, now: float
) -> Reason | None:
    """Checks 7 to 15 of Section 3.13, in that order. `now` is in seconds since 1970."""
    try:
        grant = parse(blob)
    except ValueError:
        return Reason.GRANT_MALFORMED
    if grant.namespace != capability.namespace:
        return Reason.GRANT_NAMESPACE
    key = keys.anchor(grant.namespace, grant.key_id)
    if isinstance(key, Reason):
        return key
    body, signature = blob[:-SIGNATURE_OCTETS], blob[-SIGNATURE_OCTETS:]
    try:
        key.verify(signature, _CONTEXT + body)
    except InvalidSignature:
        return Reason.GRANT_BAD_SIGNATURE
    if not grant.not_before <= now <= grant.not_after:
        return Reason.GRANT_EXPIRED
    granted = grant.prefix.split(".") if grant.prefix else []
    labels = capability.name.split(".")
    if labels[: len(granted)] != granted:
        return Reason.GRANT_CAPABILITY
    if len(labels) - len(granted) > grant.max_extra:
        return Reason.GRANT_TOO_SPECIFIC
    if origin != grant.origin:
        return Reason.ORIGIN_MISMATCH
    return None
