"""Grants: the fixed octets of Section 3.27 and checks 7 to 15 of Section 3.13."""

from dataclasses import replace

import pytest

from abr.core.reasons import Reason
from abr.crypto.grant import Grant, check, issue, parse
from abr.crypto.keys import KeyStore, key_id, private_from_seed, public_bytes
from abr.names import Capability

NETOPS = private_from_seed(b"\x11" * 32)
SECOND = private_from_seed(b"\x12" * 32)
ROGUE = private_from_seed(b"\x05" * 32)

# The GRANT attribute inside the UPDATE that Section 3.27 prints in full
VECTOR = bytes.fromhex(
    "010110ba682c8ad135130000000000000001000000006b49aaf0000000006b4b3190"
    "0e6e65746f70732e6578616d706c650c6368616e67652e6170706c79010c656173742e6578616d706c65"
    "9795c807390125c95b8111e44aaae4a69e7ebddd8b4b7905f157806f74b8161c"
    "3433e934b3fac0a9a1679ed28e431f830784850011eb6379f237a17c07ef040c"
)
GRANT = Grant(
    serial=1,
    not_before=1_799_990_000,
    not_after=1_800_090_000,
    namespace="netops.example",
    prefix="change.apply",
    max_extra=1,
    origin="east.example",
)
NOW = 1_800_000_000
CHANGE = Capability.parse("netops.example/change.apply")
KEYS = KeyStore(
    domains={}, anchors={"netops.example": [public_bytes(NETOPS), public_bytes(SECOND)]}
)

CODES = [
    Reason.GRANT_MALFORMED,
    Reason.GRANT_NAMESPACE,
    Reason.NO_TRUST_ANCHOR,
    Reason.GRANT_UNKNOWN_KEY,
    Reason.GRANT_BAD_SIGNATURE,
    Reason.GRANT_EXPIRED,
    Reason.GRANT_CAPABILITY,
    Reason.GRANT_TOO_SPECIFIC,
    Reason.ORIGIN_MISMATCH,
]


def verdict(faults):
    """What check says about a grant that has exactly these faults, all at the same time."""
    namespace = "secops.example" if Reason.GRANT_NAMESPACE in faults else "netops.example"
    signer = ROGUE if Reason.GRANT_UNKNOWN_KEY in faults else NETOPS
    known = "other.example" if Reason.NO_TRUST_ANCHOR in faults else namespace
    blob = bytearray(issue(signer, replace(GRANT, namespace=namespace)))
    if Reason.GRANT_MALFORMED in faults:
        blob[0] = 2
    if Reason.GRANT_BAD_SIGNATURE in faults:
        blob[-1] ^= 1
    name = "diag.path" if Reason.GRANT_CAPABILITY in faults else "change.apply"
    if Reason.GRANT_TOO_SPECIFIC in faults:
        name += ".a.b"
    return check(
        bytes(blob),
        Capability("netops.example", name),
        "rogue.example" if Reason.ORIGIN_MISMATCH in faults else "east.example",
        KeyStore(domains={}, anchors={known: [public_bytes(NETOPS)]}),
        GRANT.not_after + 1 if Reason.GRANT_EXPIRED in faults else NOW,
    )


def resigned(body):
    return body + NETOPS.sign(b"ABRP-GRANT-V1\0" + body)


def test_issuing_gives_the_140_octets_of_the_test_vector():
    assert len(VECTOR) == 140
    assert issue(NETOPS, GRANT) == VECTOR


def test_parsing_the_vector_gives_every_field_back():
    assert parse(VECTOR) == replace(GRANT, key_id=key_id(public_bytes(NETOPS)))


def test_a_grant_without_a_fault_is_accepted():
    assert verdict(set()) is None


@pytest.mark.parametrize("code", CODES)
def test_each_fault_alone_has_its_own_code(code):
    assert verdict({code}) is code


@pytest.mark.parametrize("first", range(len(CODES)))
def test_of_several_faults_the_first_in_the_order_of_the_checks_is_reported(first):
    assert verdict(set(CODES[first:])) is CODES[first]


def test_a_grant_signed_with_the_second_key_of_the_namespace_is_accepted():
    assert check(issue(SECOND, GRANT), CHANGE, "east.example", KEYS, NOW) is None


@pytest.mark.parametrize(
    ("now", "code"),
    [
        (GRANT.not_before - 1, Reason.GRANT_EXPIRED),
        (GRANT.not_before, None),
        (GRANT.not_after, None),
        (GRANT.not_after + 0.5, Reason.GRANT_EXPIRED),
    ],
)
def test_both_ends_of_the_validity_belong_to_it(now, code):
    assert check(VECTOR, CHANGE, "east.example", KEYS, now) is code


@pytest.mark.parametrize(
    ("prefix", "max_extra", "name", "code"),
    [
        ("change.apply", 1, "change.apply.srlinux", None),
        ("change.apply", 0, "change.apply.srlinux", Reason.GRANT_TOO_SPECIFIC),
        ("change.apply", 1, "change", Reason.GRANT_CAPABILITY),
        ("change.apply", 1, "change.applyall", Reason.GRANT_CAPABILITY),
        # An empty prefix grants the whole namespace, up to max_extra labels deep
        ("", 2, "diag.path", None),
        ("", 1, "diag.path", Reason.GRANT_TOO_SPECIFIC),
    ],
)
def test_prefix_and_extra_labels_are_counted_in_whole_labels(prefix, max_extra, name, code):
    blob = issue(NETOPS, replace(GRANT, prefix=prefix, max_extra=max_extra))
    assert check(blob, Capability("netops.example", name), "east.example", KEYS, NOW) is code


@pytest.mark.parametrize("blob", [VECTOR[:n] for n in range(140)] + [VECTOR + b"\0"])
def test_a_grant_of_the_wrong_length_is_malformed(blob):
    with pytest.raises(ValueError):
        parse(blob)
    assert check(blob, CHANGE, "east.example", KEYS, NOW) is Reason.GRANT_MALFORMED


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (b"netops.example", b"Netops.example"),
        (b"change.apply", b"change..aply"),
        (b"east.example", b"east.exampl\xe9"),
        (b"east.example", b"eastxexample"),
    ],
)
def test_a_correctly_signed_grant_with_a_broken_name_is_malformed(old, new):
    blob = resigned(VECTOR[:-64].replace(old, new))
    assert check(blob, CHANGE, "east.example", KEYS, NOW) is Reason.GRANT_MALFORMED


def test_unknown_version_and_algorithm_are_malformed_even_when_signed():
    for at in (0, 1):
        body = bytearray(VECTOR[:-64])
        body[at] = 2
        blob = resigned(bytes(body))
        assert check(blob, CHANGE, "east.example", KEYS, NOW) is Reason.GRANT_MALFORMED


def test_no_single_changed_bit_survives_the_checks():
    for bit in range(len(VECTOR) * 8):
        damaged = bytearray(VECTOR)
        damaged[bit // 8] ^= 1 << bit % 8
        assert check(bytes(damaged), CHANGE, "east.example", KEYS, NOW) is not None, bit


@pytest.mark.parametrize(
    "change",
    [
        {"namespace": "netops"},
        {"prefix": "Change"},
        {"origin": "east"},
        {"not_after": GRANT.not_before - 1},
        {"serial": -1},
        {"serial": 2**64},
        {"max_extra": 256},
    ],
)
def test_a_grant_that_could_never_work_is_not_issued(change):
    with pytest.raises(ValueError):
        issue(NETOPS, replace(GRANT, **change))
