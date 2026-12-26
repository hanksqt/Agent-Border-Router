"""Octets in and out exactly as Sections 3.4 to 3.8 say, and the reactions of Section 3.18."""

from dataclasses import replace
from hashlib import sha256

import pytest
from vectors import AT_NOC, CHANGE, DATA, GRANT, MESSAGES, OCTETS

from abr.names import Capability
from abr.wire.codec import (
    UnusableRoute,
    WireError,
    decode,
    decode_body,
    decode_header,
    encode,
)
from abr.wire.messages import MessageType, Notification, Open, Update

OTHER = Capability.parse("netops.example/diag.path")


def lp8(octets):
    return bytes([len(octets)]) + octets


def attributes(update):
    """The three attributes of an encoded UPDATE that withdraws nothing, as [flags, type, value]."""
    at = 8 + 2 + 1 + update[10]
    found = []
    while at < len(update):
        size = int.from_bytes(update[at + 2 : at + 4])
        found.append([update[at], update[at + 1], update[at + 4 : at + 4 + size]])
        at += 4 + size
    return found


def body(capability=b"netops.example/change.apply", attrs=None, withdrawn=()):
    """The body of an UPDATE from raw parts, so that every part can be wrong."""
    names = b"".join(lp8(name) for name in withdrawn)
    attrs = attributes(OCTETS["update_hops_1_2"]) if attrs is None else attrs
    return (
        len(names).to_bytes(2)
        + names
        + lp8(capability)
        + b"".join(bytes([f, t]) + len(v).to_bytes(2) + v for f, t, v in attrs)
    )


def changed(kind, value):
    """The attributes of the vector, one of them with another value."""
    return [[f, t, value if t == kind else v] for f, t, v in attributes(OCTETS["update_hops_1_2"])]


def value_of(kind):
    return next(v for _, t, v in attributes(OCTETS["update_hops_1_2"]) if t == kind)


# Section 3.27


@pytest.mark.parametrize("name", MESSAGES)
def test_encoding_gives_the_octets_of_the_test_vector(name):
    entry = DATA["messages"][name]
    octets = encode(MESSAGES[name])
    assert octets == OCTETS[name]
    assert len(octets) == entry["octets"]
    assert "sha256" not in entry or sha256(octets).hexdigest() == entry["sha256"]


@pytest.mark.parametrize("name", MESSAGES)
def test_decoding_the_test_vector_gives_the_message(name):
    assert decode(OCTETS[name]) == MESSAGES[name]


# Section 3.4


@pytest.mark.parametrize(
    ("header", "subcode"),
    [
        ("4143 01 04 0008 0000", 1),
        ("4142 02 04 0008 0000", 2),
        ("4142 01 04 0007 0000", 3),
        ("4142 01 02 4001 0000", 3),
        ("4142 01 04 0009 0000", 3),  # a KEEPALIVE has no body
        ("4142 01 00 0008 0000", 4),
        ("4142 01 05 0008 0000", 4),
        ("4143 02 05 0007 0000", 1),  # everything wrong: the first one counts
    ],
)
def test_a_bad_header_ends_the_session_with_1_and_the_subcode(header, subcode):
    with pytest.raises(WireError) as error:
        decode_header(bytes.fromhex(header))
    assert (error.value.code, error.value.subcode) == (1, subcode)


def test_the_reserved_octets_of_the_header_are_ignored_and_the_limits_belong_to_the_range():
    assert decode_header(bytes.fromhex("4142 01 04 0008 beef")) == (MessageType.KEEPALIVE, 8)
    assert decode_header(bytes.fromhex("4142 01 02 4000 0000")) == (MessageType.UPDATE, 16384)


# Section 3.5


def test_every_truncated_open_is_malformed():
    full = OCTETS["open"][8:]
    for size in range(len(full)):
        with pytest.raises(WireError) as error:
            decode_body(MessageType.OPEN, full[:size])
        assert (error.value.code, error.value.subcode) == (2, 1), size


@pytest.mark.parametrize(
    "octets",
    [
        "0003 03 00 0001020304050607 0c 656173742e6578616d706c65 0000 ff",  # left over
        "0003 03 00 0001020304050607 0c 456173742e6578616d706c65 0000",  # upper case
        "0003 03 00 0001020304050607 0c e96173742e6578616d706c65 0000",  # not ASCII
        "0003 03 00 0001020304050607 0c 656173742e6578616d706c65 0003 01 02 61",  # parameter cut
    ],
)
def test_an_open_that_does_not_parse_is_2_1(octets):
    with pytest.raises(WireError) as error:
        decode_body(MessageType.OPEN, bytes.fromhex(octets))
    assert (error.value.code, error.value.subcode) == (2, 1)


def test_unknown_parameters_reserved_octets_and_low_hold_times_do_not_break_an_open():
    octets = "0000 09 ff 0001020304050607 0c 656173742e6578616d706c65 0008 63 01 00 01 03 616272"
    parsed = decode_body(MessageType.OPEN, bytes.fromhex(octets))
    assert parsed == Open(0, 9, bytes(range(8)), "east.example", "abr")


# Section 3.6 and 3.18, row 1


@pytest.mark.parametrize(
    "octets",
    [
        b"",
        b"\x00",
        b"\x00\x05\x03abc",  # the list is shorter than it says
        b"\x00\x03\x05ab\x00",  # a name runs over the end of the list
        b"\x00\x00",  # no capability length
        b"\x00\x00\x05abc",  # capability cut off
        b"\x00\x00\x00\x80\x01\x00\x00",  # attributes, but nothing announced
    ],
)
def test_an_update_that_cannot_be_split_ends_the_session_with_3_1(octets):
    with pytest.raises(WireError) as error:
        decode_body(MessageType.UPDATE, octets)
    assert (error.value.code, error.value.subcode) == (3, 1)


# Section 3.18, row 2

ORIGIN, PATH, GRANT_TYPE = 1, 2, 3
VECTOR = attributes(OCTETS["update_hops_1_2"])
LIFETIME = 8  # offset inside ORIGIN
HOP = value_of(PATH)[1 : 1 + 86]  # east's hop, 12 + 1 + 1 + 8 + 64 octets
DIRECTION = 1 + 13  # offset of the first direction inside PATH


def with_octets(value, at, octets):
    return value[:at] + octets + value[at + len(octets) :]


BROKEN = {
    "no ORIGIN": VECTOR[1:],
    "no PATH": [VECTOR[0], VECTOR[2]],
    "no GRANT": VECTOR[:2],
    "no attributes": [],
    "ORIGIN twice": [VECTOR[0], *VECTOR],
    "GRANT twice": [*VECTOR, VECTOR[2]],
    "ORIGIN too short": changed(ORIGIN, value_of(ORIGIN)[:-1]),
    "ORIGIN too long": changed(ORIGIN, value_of(ORIGIN) + b"\0"),
    "lifetime 9": changed(ORIGIN, with_octets(value_of(ORIGIN), LIFETIME, b"\x00\x09")),
    "lifetime 3601": changed(ORIGIN, with_octets(value_of(ORIGIN), LIFETIME, b"\x0e\x11")),
    "PATH empty": changed(PATH, b""),
    "PATH cut": changed(PATH, value_of(PATH)[:-1]),
    "PATH too long": changed(PATH, value_of(PATH) + b"\0"),
    "0 hops": changed(PATH, b"\0"),
    "17 hops": changed(PATH, bytes([17]) + HOP * 17),
    "direction 3": changed(PATH, with_octets(value_of(PATH), DIRECTION, b"\x03")),
    "unknown and critical": [*VECTOR, [0x80, 9, b"x"]],
}


@pytest.mark.parametrize("what", BROKEN)
def test_a_broken_attribute_costs_only_the_route(what):
    octets = body(attrs=BROKEN[what], withdrawn=[str(OTHER).encode()])
    with pytest.raises(UnusableRoute) as error:
        decode_body(MessageType.UPDATE, octets)
    assert error.value.capability == CHANGE
    assert error.value.withdrawn == (OTHER,)
    assert not error.value.bad_name


def test_an_attribute_that_runs_over_the_end_costs_only_the_route():
    with pytest.raises(UnusableRoute) as error:
        decode_body(MessageType.UPDATE, body()[:-1])
    assert error.value.capability == CHANGE


def test_the_limits_themselves_are_allowed():
    for lifetime in (b"\x00\x0a", b"\x0e\x10"):
        attrs = changed(ORIGIN, with_octets(value_of(ORIGIN), LIFETIME, lifetime))
        update = decode_body(MessageType.UPDATE, body(attrs=attrs))
        assert update.route.origin.lifetime == int.from_bytes(lifetime)
    update = decode_body(MessageType.UPDATE, body(attrs=changed(PATH, bytes([16]) + HOP * 16)))
    assert len(update.route.path) == 16


def test_an_unknown_attribute_without_the_critical_flag_is_dropped():
    octets = body(attrs=[[0x00, 9, b"x"], *VECTOR, [0x7F, 200, b""]])
    update = decode_body(MessageType.UPDATE, octets)
    assert update == MESSAGES["update_hops_1_2"]
    assert encode(update) == OCTETS["update_hops_1_2"]


def test_attributes_may_come_in_any_order():
    update = decode_body(MessageType.UPDATE, body(attrs=VECTOR[::-1]))
    assert update == MESSAGES["update_hops_1_2"]


def test_unknown_flag_bits_and_the_reserved_octet_of_origin_are_passed_on():
    value = with_octets(value_of(ORIGIN), 10, b"\xff\xee")
    octets = body(attrs=changed(ORIGIN, value))
    update = decode_body(MessageType.UPDATE, octets)
    assert update.route.origin.safe
    assert encode(update)[8:] == octets


# Section 3.18, row 3


@pytest.mark.parametrize(
    ("octets", "capability"),
    [
        (body(capability=b"netops.example/Change"), None),
        (body(capability=b"netops.example/chang\xe9"), None),
        (body(attrs=changed(PATH, value_of(PATH).replace(b"hub.", b"HUB."))), CHANGE),
        (body(withdrawn=[b"", b"netops.example/diag.path"]), CHANGE),
        (body(withdrawn=[b"netops", b"netops.example/diag.path"], attrs=[], capability=b""), None),
    ],
)
def test_a_broken_name_is_marked_as_such_and_valid_withdrawals_still_count(octets, capability):
    with pytest.raises(UnusableRoute) as error:
        decode_body(MessageType.UPDATE, octets)
    assert error.value.bad_name
    assert error.value.capability == capability
    assert error.value.withdrawn == ((OTHER,) if b"diag.path" in octets else ())


# Section 3.7


def test_a_notification_text_is_cut_at_200_octets_without_breaking_a_character():
    octets = encode(Notification(6, 2, "\u00e9" * 150))
    assert len(octets) <= 8 + 2 + 200
    assert decode(octets) == Notification(6, 2, "\u00e9" * 100)


def test_a_notification_that_is_not_utf_8_is_still_a_notification():
    assert decode_body(MessageType.NOTIFICATION, b"\x06\x02\xff").text == "\ufffd"
    with pytest.raises(WireError):
        decode_body(MessageType.NOTIFICATION, b"\x06")


# Limits of the encoder


def test_the_longest_possible_route_fits_into_one_message():
    label = "a" * 63
    domain = f"{label}.{label}.{label}.{'b' * 61}"
    hops = tuple(replace(AT_NOC.path[0], domain=domain) for _ in range(16))
    capability = Capability.parse(f"a.bc/{label}.{label}.{label}.{'b' * 58}")
    update = Update(route=replace(AT_NOC, capability=capability, path=hops, grant=GRANT * 6))
    assert decode(encode(update)) == update


def test_a_message_that_is_too_long_is_not_sent():
    with pytest.raises(ValueError, match="16384"):
        encode(Update(withdrawn=(CHANGE,) * 600))
