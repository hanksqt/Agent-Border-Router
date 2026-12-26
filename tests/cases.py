"""Names and messages just inside and just outside every limit of Sections 3.2 to 3.10.

Both decoders, the codec in Python and the dissector in Lua, have to say the same about them.
"""

from vectors import GRANT as GRANT_VALUE
from vectors import OCTETS

LONG = "a" * 63
DOMAIN_253 = f"{LONG}.{LONG}.{LONG}.{'b' * 61}"
CAPABILITY_255 = f"a.bc/{LONG}.{LONG}.{LONG}.{'b' * 58}"

GOOD_DOMAINS = ["east.example", "a.b", "1.2", "x-y.example", "a--b.c", f"{LONG}.example"]
GOOD_DOMAINS += [DOMAIN_253]
BAD_DOMAINS = [
    "",
    "example",  # one label is not a domain
    "East.example",
    "east..example",
    ".example",
    "example.",
    "east.example.",
    "-a.example",
    "a-.example",
    "a_b.example",
    "*.example",
    " east.example",
    "east.example\n",
    "east.example\0",
    "\u00e9ast.example",
    "\u0435ast.example",  # Cyrillic letter that looks like e
    "east.example/",
    f"a{LONG}.example",
    f"{DOMAIN_253}b",
]
GOOD_CAPABILITIES = [
    "netops.example/change.apply",
    "a.b/c",
    "netops.example/1.2.3.4.5.6.7.8",
    CAPABILITY_255,
]
BAD_CAPABILITIES = [
    "",
    "netops.example",
    "netops.example/",
    "/change.apply",
    "netops/change.apply",
    "netops.example/change/apply",
    "netops.example/Change.apply",
    "netops.example/change..apply",
    "netops.example/.apply",
    "netops.example/change.apply\n",
    "netops.example/change apply",
    "netops.example/1.2.3.4.5.6.7.8.9",
    f"{CAPABILITY_255}b",
]


def lp8(octets):
    return bytes([len(octets)]) + octets


# UPDATEs from raw parts

ORIGIN, PATH, GRANT = 1, 2, 3


def _attributes(update):
    """The attributes of an UPDATE that withdraws nothing, as [flags, type, value]."""
    at = 8 + 2 + 1 + update[10]
    found = []
    while at < len(update):
        size = int.from_bytes(update[at + 2 : at + 4])
        found.append([update[at], update[at + 1], update[at + 4 : at + 4 + size]])
        at += 4 + size
    return found


VECTOR = _attributes(OCTETS["update_hops_1_2"])
VALUE = {kind: value for _, kind, value in VECTOR}


def body(capability=b"netops.example/change.apply", attrs=VECTOR, withdrawn=()):
    """The body of an UPDATE. What is not given is as in the test vector with two hops."""
    names = b"".join(lp8(name) for name in withdrawn)
    return (
        len(names).to_bytes(2)
        + names
        + lp8(capability)
        + b"".join(bytes([f, t]) + len(v).to_bytes(2) + v for f, t, v in attrs)
    )


def message(kind, octets):
    return b"AB\x01" + bytes([kind]) + (8 + len(octets)).to_bytes(2) + bytes(2) + octets


def changed(kind, value):
    """The attributes of the vector, one of them with another value."""
    return [[f, t, value if t == kind else v] for f, t, v in VECTOR]


def with_octets(value, at, octets):
    return value[:at] + octets + value[at + len(octets) :]


def hop(domain=b"east.example"):
    """A hop that goes up, with an empty key ID and signature."""
    return lp8(domain) + bytes(1 + 8 + 64)


def path(count, *hops):
    return changed(PATH, bytes([count]) + b"".join(hops))


_LIFETIME = 8  # offset inside ORIGIN
_DIRECTION = 1 + 13  # offset of the first direction inside PATH


def lifetime(seconds):
    return changed(ORIGIN, with_octets(VALUE[ORIGIN], _LIFETIME, seconds.to_bytes(2)))


UNUSABLE = {  # attributes that cost the route, but not the session (Section 3.18)
    "no ORIGIN": VECTOR[1:],
    "no PATH": [VECTOR[0], VECTOR[2]],
    "no GRANT": VECTOR[:2],
    "no attributes": [],
    "ORIGIN twice": [VECTOR[0], *VECTOR],
    "GRANT twice": [*VECTOR, VECTOR[2]],
    "ORIGIN too short": changed(ORIGIN, VALUE[ORIGIN][:-1]),
    "ORIGIN too long": changed(ORIGIN, VALUE[ORIGIN] + b"\0"),
    "lifetime 9": lifetime(9),
    "lifetime 3601": lifetime(3601),
    "PATH empty": changed(PATH, b""),
    "PATH cut": changed(PATH, VALUE[PATH][:-1]),
    "PATH too long": changed(PATH, VALUE[PATH] + b"\0"),
    "0 hops": path(0),
    "17 hops": path(17, *[hop()] * 17),
    "direction 3": changed(PATH, with_octets(VALUE[PATH], _DIRECTION, b"\x03")),
    "unknown and critical": [*VECTOR, [0x80, 9, b"x"]],
}
USABLE = {
    "as in the vector": VECTOR,
    "lifetime 10": lifetime(10),
    "lifetime 3600": lifetime(3600),
    "16 hops": path(16, *[hop()] * 16),
    "unknown, not critical": [[0x00, 9, b"x"], *VECTOR, [0x7F, 200, b""]],
    "another order": VECTOR[::-1],
    "unknown flags in ORIGIN": changed(ORIGIN, with_octets(VALUE[ORIGIN], 10, b"\xff\xee")),
    "unknown attribute flags": [[0x7F, kind, value] for _, kind, value in VECTOR],
}
BAD_GRANTS = {
    "empty": b"",
    "version 2": b"\x02" + GRANT_VALUE[1:],
    "algorithm 2": with_octets(GRANT_VALUE, 1, b"\x02"),
    "cut": GRANT_VALUE[:-1],
    "too long": GRANT_VALUE + b"\0",
    "bad namespace": GRANT_VALUE.replace(b"netops.example", b"netops_example"),
    "bad prefix": GRANT_VALUE.replace(b"change.apply", b"change..aply"),
    "bad origin": GRANT_VALUE.replace(b"east.example", b"east.Example"),
}
GOOD_GRANTS = {
    "as in the vector": GRANT_VALUE,
    "the whole namespace": GRANT_VALUE.replace(lp8(b"change.apply"), lp8(b"")),
}
BAD_OPENS = {  # bodies
    "left over": "0003 03 00 0001020304050607 0c 656173742e6578616d706c65 0000 ff",
    "upper case": "0003 03 00 0001020304050607 0c 456173742e6578616d706c65 0000",
    "not ASCII": "0003 03 00 0001020304050607 0c e96173742e6578616d706c65 0000",
    "parameter cut": "0003 03 00 0001020304050607 0c 656173742e6578616d706c65 0003 01 02 61",
}
GOOD_OPENS = {
    "unknown parameter, reserved octet, role and hold time": "0000 09 ff 0001020304050607 "
    "0c 656173742e6578616d706c65 0008 63 01 00 01 03 616272",
}


def edges():
    """Every case above as (what, message, is it malformed)."""

    def names(good, bad, build):
        for name in (*good, *bad):
            if len(octets := name.encode()) <= 255:  # a longer one cannot be written down
                yield repr(name), message(2, build(octets)), name in bad

    yield from names(GOOD_CAPABILITIES, BAD_CAPABILITIES, lambda name: body(capability=name))
    yield from names(GOOD_CAPABILITIES, BAD_CAPABILITIES, lambda name: body(withdrawn=[name]))
    yield from names(GOOD_DOMAINS, BAD_DOMAINS, lambda name: body(attrs=path(1, hop(name))))
    for cases, bad in ((USABLE, False), (UNUSABLE, True)):
        for what, attrs in cases.items():
            yield what, message(2, body(attrs=attrs)), bad
    for cases, bad in ((GOOD_GRANTS, False), (BAD_GRANTS, True)):
        for what, value in cases.items():
            yield f"grant: {what}", message(2, body(attrs=changed(GRANT, value))), bad
    for cases, bad in ((GOOD_OPENS, False), (BAD_OPENS, True)):
        for what, digits in cases.items():
            yield f"OPEN: {what}", message(1, bytes.fromhex(digits)), bad
    for name in ("open", "update_hops_1_2"):
        kind, whole = OCTETS[name][3], OCTETS[name][8:]
        for size in range(len(whole)):
            yield f"{name} cut at {size}", message(kind, whole[:size]), True
