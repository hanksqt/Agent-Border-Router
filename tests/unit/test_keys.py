"""Ed25519 keys: files, key IDs and the store that knows which key belongs to whom."""

import base64
import os
import stat

import pytest

from abr.core.reasons import Reason
from abr.crypto.keys import (
    KeyStore,
    key_id,
    load_private,
    new_key,
    private_from_seed,
    public_bytes,
    save_private,
    write_private,
)

# Seed octet, public key and key ID from Section 3.27
VECTORS = {
    "east.example": (
        0x01,
        "8a88e3dd7409f195fd52db2d3cba5d72ca6709bf1d94121bf3748801b40f6f5c",
        "34750f98bd59fcfc",
    ),
    "west.example": (
        0x02,
        "8139770ea87d175f56a35466c34c7ecccb8d8a91b4ee37a25df60f5b8fc9b394",
        "6a3803d5f059902a",
    ),
    "hub.example": (
        0x03,
        "ed4928c628d1c2c6eae90338905995612959273a5c63f93636c14614ac8737d1",
        "b62e867fa2f33afe",
    ),
    "noc.example": (
        0x04,
        "ca93ac1705187071d67b83c7ff0efe8108e8ec4530575d7726879333dbdabe7c",
        "c5b940ed3f65c391",
    ),
    "rogue.example": (
        0x05,
        "6e7a1cdd29b0b78fd13af4c5598feff4ef2a97166e3ca6f2e4fbfccd80505bf1",
        "7599776c3085e3f9",
    ),
    "netops.example": (
        0x11,
        "d04ab232742bb4ab3a1368bd4615e4e6d0224ab71a016baf8520a332c9778737",
        "10ba682c8ad13513",
    ),
}


def public(name):
    return bytes.fromhex(VECTORS[name][1])


@pytest.mark.parametrize("name", VECTORS)
def test_public_key_and_key_id_match_the_test_vectors(name):
    seed, public_hex, id_hex = VECTORS[name]
    key = private_from_seed(bytes([seed]) * 32)
    assert public_bytes(key).hex() == public_hex
    assert key_id(public_bytes(key)).hex() == id_hex


def test_a_private_key_survives_the_way_through_a_file(tmp_path):
    key = new_key()
    save_private(tmp_path / "domain.key", key)
    assert load_private(tmp_path / "domain.key").private_bytes_raw() == key.private_bytes_raw()


def test_private_files_are_never_readable_by_others_whatever_the_umask_is(tmp_path):
    old = os.umask(0)
    try:
        write_private(tmp_path / "domain.key", b"secret")
    finally:
        os.umask(old)
    assert stat.S_IMODE((tmp_path / "domain.key").stat().st_mode) == 0o600


def test_an_existing_private_file_is_never_overwritten(tmp_path):
    write_private(tmp_path / "domain.key", b"first")
    with pytest.raises(FileExistsError):
        write_private(tmp_path / "domain.key", b"second")
    assert (tmp_path / "domain.key").read_bytes() == b"first"


@pytest.mark.parametrize(
    "content", [b"", b"not base64!", base64.b64encode(b"x" * 31), base64.b64encode(b"x" * 33)]
)
def test_a_broken_key_file_is_refused_without_showing_its_content(tmp_path, content):
    (tmp_path / "domain.key").write_bytes(content)
    with pytest.raises(ValueError, match="domain.key") as error:
        load_private(tmp_path / "domain.key")
    assert not content or content.decode() not in str(error.value)


def test_both_keys_of_a_name_are_found_and_a_third_is_refused():
    east, west, hub = public("east.example"), public("west.example"), public("hub.example")
    store = KeyStore(domains={"east.example": [east, west]}, anchors={})
    for key in (east, west):
        found = store.domain_key("east.example", key_id(key))
        assert not isinstance(found, Reason)
        assert found.public_bytes_raw() == key
    with pytest.raises(ValueError, match="east.example"):
        KeyStore(domains={"east.example": [east, west, hub]}, anchors={})
    with pytest.raises(ValueError, match="east.example"):
        KeyStore(domains={"east.example": []}, anchors={})


def test_an_unknown_name_and_an_unknown_key_are_two_different_answers():
    east, west = public("east.example"), public("west.example")
    store = KeyStore(domains={"east.example": [east]}, anchors={"netops.example": [east]})
    assert store.domain_key("west.example", key_id(east)) is Reason.NO_KEY
    assert store.domain_key("east.example", key_id(west)) is Reason.UNKNOWN_KEY
    assert store.anchor("secops.example", key_id(east)) is Reason.NO_TRUST_ANCHOR
    assert store.anchor("netops.example", key_id(west)) is Reason.GRANT_UNKNOWN_KEY


def test_anchors_do_not_count_as_domain_keys_and_the_other_way_round():
    east = public("east.example")
    store = KeyStore(domains={"a.example": [east]}, anchors={"b.example": [east]})
    assert store.anchor("a.example", key_id(east)) is Reason.NO_TRUST_ANCHOR
    assert store.domain_key("b.example", key_id(east)) is Reason.NO_KEY


def test_the_store_is_read_from_two_yaml_files(tmp_path):
    text = base64.b64encode(public("east.example")).decode()
    (tmp_path / "domains.yaml").write_text(f"east.example: [{text}]\n")
    (tmp_path / "anchors.yaml").write_text(f"netops.example:\n  - {text}\n")
    store = KeyStore.load(tmp_path / "domains.yaml", tmp_path / "anchors.yaml")
    wanted = key_id(public("east.example"))
    assert not isinstance(store.domain_key("east.example", wanted), Reason)
    assert not isinstance(store.anchor("netops.example", wanted), Reason)


@pytest.mark.parametrize(
    "content",
    [
        "",
        "- east.example",
        "east.example: x",
        "East.example: [x]",
        "east.example: [eA==]",
        "a.b: 3",
        "a.b: [3]",
    ],
)
def test_a_broken_trust_file_is_refused_with_its_name(tmp_path, content):
    (tmp_path / "domains.yaml").write_text(content)
    (tmp_path / "anchors.yaml").write_text("{}")
    with pytest.raises(ValueError, match="domains.yaml"):
        KeyStore.load(tmp_path / "domains.yaml", tmp_path / "anchors.yaml")
