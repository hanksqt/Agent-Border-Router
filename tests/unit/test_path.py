"""The chain of signatures of Section 3.9 and checks 16 to 18 of Section 3.13."""

from dataclasses import replace
from itertools import product

import pytest
from vectors import AT_HUB, AT_NOC, DATA, GRANT, KEYS, NAMESPACE, OCTETS, ORIGIN, PRIVATE

from abr.core.reasons import Reason
from abr.crypto import grant
from abr.crypto.keys import KeyStore, public_bytes
from abr.crypto.path import base, check, digests, extend, is_valley_free
from abr.names import Capability
from abr.wire.codec import UnusableRoute, WireError, decode
from abr.wire.messages import Direction, Hop, Route, Update

EAST, HUB, NOC, ROGUE = "east.example", "hub.example", "noc.example", "rogue.example"
NOW = 1_800_000_000


def judge(route, me):
    """Grant, hop signatures and shape of the path, in the order of Section 3.13."""
    code = grant.check(route.grant, route.capability, route.path[0].domain, KEYS, NOW)
    if code:
        return code
    if fault := check(route, me, KEYS):
        return fault
    return None if is_valley_free(route.path) else Reason.ROUTE_LEAK


def hop_changed(route, index, **changes):
    hops = list(route.path)
    hops[index] = replace(hops[index], **changes)
    return replace(route, path=tuple(hops))


# The values of Section 3.27


def test_base_first_digest_and_both_signatures_match_the_vectors():
    expected = DATA["intermediate"]
    assert base(AT_NOC).hex() == expected["base"]
    assert next(iter(digests(AT_NOC, NOC))).hex() == expected["t1"]
    empty = Route(AT_NOC.capability, ORIGIN, (), GRANT)
    first = extend(PRIVATE[EAST], empty, EAST, Direction.UP, HUB)
    second = extend(PRIVATE[HUB], first, HUB, Direction.DOWN, NOC)
    assert first == AT_HUB
    assert second == AT_NOC


# The last table of Section 3.27


def variation(change):
    if change == "none":
        return AT_NOC
    if change == "safe flag set on the way":
        return replace(AT_NOC, origin=replace(ORIGIN, flags=1))
    if change == "card digest replaced":
        return replace(AT_NOC, origin=replace(ORIGIN, card_digest=bytes(32)))
    if change == "direction of hop 1 changed":
        return hop_changed(AT_NOC, 0, direction=1)
    if change == "hop 2 cut out, rogue signs after east":
        return extend(PRIVATE[ROGUE], AT_HUB, ROGUE, Direction.LATERAL, NOC)
    if change == "east's grant, path is only rogue":
        empty = replace(AT_NOC, path=())
        return extend(PRIVATE[ROGUE], empty, ROGUE, Direction.LATERAL, NOC)
    if change == "two more labels":
        return replace(AT_NOC, capability=Capability.parse(f"{NAMESPACE}/change.apply.a.b"))
    if change == "another name":
        return replace(AT_NOC, capability=Capability.parse(f"{NAMESPACE}/diag.path"))
    if change == "leaked by rogue, all signatures real":
        to_rogue = extend(PRIVATE[HUB], AT_HUB, HUB, Direction.DOWN, ROGUE)
        return extend(PRIVATE[ROGUE], to_rogue, ROGUE, Direction.LATERAL, NOC)
    raise AssertionError(change)


VARIATIONS = [
    ("none", NOC, None),
    ("none", ROGUE, (Reason.BAD_HOP_SIGNATURE, HUB)),
    ("safe flag set on the way", NOC, (Reason.BAD_HOP_SIGNATURE, EAST)),
    ("card digest replaced", NOC, (Reason.BAD_HOP_SIGNATURE, EAST)),
    ("direction of hop 1 changed", NOC, (Reason.BAD_HOP_SIGNATURE, EAST)),
    ("hop 2 cut out, rogue signs after east", NOC, (Reason.BAD_HOP_SIGNATURE, EAST)),
    ("east's grant, path is only rogue", NOC, Reason.ORIGIN_MISMATCH),
    ("two more labels", NOC, Reason.GRANT_TOO_SPECIFIC),
    ("another name", NOC, Reason.GRANT_CAPABILITY),
    ("leaked by rogue, all signatures real", NOC, Reason.ROUTE_LEAK),
]


@pytest.mark.parametrize(("change", "me", "verdict"), VARIATIONS)
def test_every_variation_of_the_vector_is_judged_as_the_table_says(change, me, verdict):
    assert judge(variation(change), me) == verdict


# More ways to lie


@pytest.mark.parametrize(
    "lie",
    [
        lambda r: hop_changed(r, 0, domain="west.example"),
        lambda r: hop_changed(r, 0, signature=bytes(64)),
        lambda r: hop_changed(r, 1, direction=1),
        lambda r: replace(r, path=r.path[::-1]),
        lambda r: replace(r, origin=replace(r.origin, issued=r.origin.issued + 1)),
        lambda r: replace(r, origin=replace(r.origin, lifetime=61)),
        lambda r: replace(r, origin=replace(r.origin, flags=0x80)),
        lambda r: replace(r, origin=replace(r.origin, reserved=1)),
        lambda r: replace(r, grant=r.grant[:-1] + b"\0"),
        lambda r: replace(r, capability=Capability.parse(f"{NAMESPACE}/change.apply.x")),
    ],
)
def test_nothing_in_a_signed_route_can_be_changed(lie):
    assert check(AT_NOC, NOC, KEYS) is None
    assert check(lie(AT_NOC), NOC, KEYS) is not None


def test_no_flipped_bit_on_the_wire_gets_another_route_accepted():
    whole = OCTETS["update_hops_1_2"]
    accepted = []
    for bit in range(len(whole) * 8):
        octets = bytearray(whole)
        octets[bit // 8] ^= 1 << bit % 8
        try:
            read = decode(bytes(octets))
        except WireError, UnusableRoute:
            continue
        if isinstance(read, Update) and read.route and judge(read.route, NOC) is None:
            accepted.append(read.route)
    # Only bits that mean nothing: 16 reserved ones in the header, 3 times 7 unknown flags
    # and the critical flag of 3 attributes that we know anyway
    assert accepted == [AT_NOC] * (16 + 3 * 8)


def test_a_missing_key_comes_before_a_wrong_key_id_and_that_before_a_bad_signature():
    broken = hop_changed(AT_NOC, 0, signature=bytes(64))
    only_east = KeyStore(domains={EAST: [public_bytes(PRIVATE[EAST])]}, anchors={})
    assert check(broken, NOC, only_east) == (Reason.NO_KEY, HUB)
    wrong_id = hop_changed(broken, 0, key_id=bytes(8))
    assert check(wrong_id, NOC, only_east) == (Reason.NO_KEY, HUB)
    assert check(wrong_id, NOC, KEYS) == (Reason.UNKNOWN_KEY, EAST)
    assert check(broken, NOC, KEYS) == (Reason.BAD_HOP_SIGNATURE, EAST)


def test_a_hop_signed_with_the_second_key_of_its_domain_is_accepted():
    second = PRIVATE["west.example"]
    keys = KeyStore(domains={EAST: [public_bytes(PRIVATE[EAST]), public_bytes(second)]}, anchors={})
    route = extend(second, replace(AT_NOC, path=()), EAST, Direction.LATERAL, NOC)
    assert check(route, NOC, keys) is None


def test_only_up_then_at_most_one_sideways_then_down_is_valley_free():
    allowed = {
        *["0", "1", "2", "00", "01", "02", "12", "22"],
        *["000", "001", "002", "012", "022", "122", "222"],
        *["0000", "0001", "0002", "0012", "0022", "0122", "0222", "1222", "2222"],
    }
    for length in range(1, 5):
        for directions in product("012", repeat=length):
            text = "".join(directions)
            path = tuple(Hop("a.example", int(d), bytes(8), bytes(64)) for d in directions)
            assert is_valley_free(path) is (text in allowed), text
