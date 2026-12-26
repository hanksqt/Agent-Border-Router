"""Ed25519 keys: files, key IDs, and the store that knows which key belongs to whom."""

from __future__ import annotations

import base64
import os
from collections.abc import Mapping, Sequence
from hashlib import sha256
from pathlib import Path
from typing import Self

import yaml
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from abr.core.reasons import Reason
from abr.names import check_domain

type _Table = dict[str, dict[bytes, Ed25519PublicKey]]


def new_key() -> Ed25519PrivateKey:
    return Ed25519PrivateKey.generate()


def private_from_seed(seed: bytes) -> Ed25519PrivateKey:
    return Ed25519PrivateKey.from_private_bytes(seed)


def public_bytes(key: Ed25519PrivateKey) -> bytes:
    return key.public_key().public_bytes_raw()


def key_id(public: bytes) -> bytes:
    return sha256(public).digest()[:8]


def write_private(path: Path, data: bytes) -> None:
    """Create a file that only its owner can read. Never overwrites one that exists."""
    # The mode is set at creation: a chmod afterwards would leave a moment to read the file.
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as file:
        file.write(data)


def save_private(path: Path, key: Ed25519PrivateKey) -> None:
    write_private(path, base64.b64encode(key.private_bytes_raw()) + b"\n")


def load_private(path: Path) -> Ed25519PrivateKey:
    try:
        return private_from_seed(_from_base64(path.read_text()))
    except ValueError:
        raise ValueError(f"{path}: not a private key (32 octets in base64)") from None


class KeyStore:
    """The public keys this gateway trusts, one or two per name.

    Two, so that a key can be replaced without a gap. The key ID says which one was used.
    """

    def __init__(
        self, domains: Mapping[str, Sequence[bytes]], anchors: Mapping[str, Sequence[bytes]]
    ) -> None:
        self._domains = _index(domains)
        self._anchors = _index(anchors)

    @classmethod
    def load(cls, domains: Path, anchors: Path) -> Self:
        """Read two YAML files that map a name to a list of public keys in base64."""
        return cls(_read(domains), _read(anchors))

    def domain_key(self, domain: str, wanted: bytes) -> Ed25519PublicKey | Reason:
        if domain not in self._domains:
            return Reason.NO_KEY
        return self._domains[domain].get(wanted, Reason.UNKNOWN_KEY)

    def anchor(self, namespace: str, wanted: bytes) -> Ed25519PublicKey | Reason:
        if namespace not in self._anchors:
            return Reason.NO_TRUST_ANCHOR
        return self._anchors[namespace].get(wanted, Reason.GRANT_UNKNOWN_KEY)


def _index(names: Mapping[str, Sequence[bytes]]) -> _Table:
    table: _Table = {}
    for name, keys in names.items():
        if not 1 <= len(keys) <= 2:
            raise ValueError(f"{name}: needs one or two public keys, found {len(keys)}")
        table[name] = {key_id(key): Ed25519PublicKey.from_public_bytes(key) for key in keys}
    return table


def _read(path: Path) -> dict[str, list[bytes]]:
    try:
        names = yaml.safe_load(path.read_text())
        if not isinstance(names, dict):
            raise ValueError("expected lines like east.example: [public key]")
        return {
            check_domain(name): [_from_base64(key) for key in keys] for name, keys in names.items()
        }
    except (ValueError, TypeError, AttributeError, yaml.YAMLError) as error:
        raise ValueError(f"{path}: {error}") from error


def _from_base64(text: str) -> bytes:
    octets = base64.b64decode(text.strip(), validate=True)
    if len(octets) != 32:
        raise ValueError(f"a key has 32 octets, not {len(octets)}")
    return octets
