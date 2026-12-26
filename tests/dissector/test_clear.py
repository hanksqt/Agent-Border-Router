"""A second, independent decoder: TShark with wireshark/abrp.lua reads what the codec writes."""

from random import Random

import pytest
from cases import edges
from damage import damaged, write_pcap
from vectors import AT_NOC, DATA, OCTETS

from abr import ROOT
from abr.checks.common import tshark
from abr.crypto import grant
from abr.wire.codec import UnusableRoute, WireError, decode, encode
from abr.wire.messages import Update

GOLDEN = ROOT / "tests/golden/abrp-clear.pcap"
ORDER = [
    *("open", "keepalive", "update_hop_1", "update_hops_1_2"),
    *("end_of_rib", "withdraw", "notification"),
]
PROBLEM = "abrp.malformed || _ws.malformed || _ws.lua.error"


def read(capture, *argv):
    return tshark(capture, "-d", "tcp.port==61179,abrp", *argv)


def fields(capture, *names, only="abrp"):
    """One row per packet. A field that appears more than once gives its values joined by |."""
    chosen = [option for name in names for option in ("-e", name)]
    layout = ("-T", "fields", "-E", "occurrence=a", "-E", "aggregator=|")
    text = read(capture, "-Y", only, *layout, *chosen)
    return [line.split("\t") for line in text.splitlines()]


# The golden capture against Section 3.27

HEADERS = {
    name: {
        "abrp.magic": "0x4142",
        "abrp.version": "1",
        "abrp.type": str(kind),
        "abrp.length": str(DATA["messages"][name]["octets"]),
    }
    for name, kind in zip(ORDER, (1, 4, 2, 2, 2, 2, 3), strict=True)
}
KEY = {name: key["key_id"] for name, key in DATA["keys"].items()}
SIGNATURES = [DATA["intermediate"][f"signature_{number}"] for number in (1, 2)]
CAPABILITY = "netops.example/change.apply"
ROUTE = {
    "abrp.update.capability": CAPABILITY,
    "abrp.attr.type": "1|2|3",
    "abrp.attr.critical": "True|True|True",
    "abrp.origin.issued": "1800000000000",
    "abrp.origin.lifetime": "60",
    "abrp.origin.safe": "False",
    "abrp.origin.card_digest": "8367cd66fdd136bba8ba23f8805bb050dd6289401c8ec3b0be44a3c233eef90d",
    "abrp.grant.namespace": "netops.example",
    "abrp.grant.prefix": "change.apply",
    "abrp.grant.max_extra": "1",
    "abrp.grant.origin": "east.example",
}
BODIES = {
    "open": {
        "abrp.open.hold_time": "3",
        "abrp.open.role": "3",
        "abrp.open.boot_id": "0001020304050607",
        "abrp.open.domain": "east.example",
    },
    "keepalive": {},
    "update_hop_1": {
        **ROUTE,
        "abrp.attr.length": "44|87|140",
        "abrp.path.domain": "east.example",
        "abrp.path.direction": "0",
        "abrp.path.key_id": KEY["east.example"],
        "abrp.path.signature": SIGNATURES[0],
    },
    "update_hops_1_2": {
        **ROUTE,
        "abrp.attr.length": "44|172|140",
        "abrp.path.domain": "east.example|hub.example",
        "abrp.path.direction": "0|2",
        "abrp.path.key_id": f"{KEY['east.example']}|{KEY['hub.example']}",
        "abrp.path.signature": "|".join(SIGNATURES),
    },
    "end_of_rib": {"abrp.update.eor": "True"},
    "withdraw": {"abrp.update.withdrawn": CAPABILITY},
    "notification": {
        "abrp.notification.code": "4",
        "abrp.notification.subcode": "0",
        "abrp.notification.text": "hold timer expired",
    },
}


def test_every_field_of_the_golden_capture_equals_the_test_vectors():
    expected = [HEADERS[name] | BODIES[name] for name in ORDER]
    names = sorted({name for row in expected for name in row})
    assert len(names) == 29  # all of Section 7.4 except abrp.malformed
    rows = fields(GOLDEN, *names)
    assert [dict(zip(names, row, strict=True)) for row in rows] == [
        {name: row.get(name, "") for name in names} for row in expected
    ]


def test_the_info_column_shows_type_capability_and_path_nearest_first():
    assert [row[0] for row in fields(GOLDEN, "_ws.col.info")] == [
        "OPEN east.example, customer, hold time 3 s",
        "KEEPALIVE",
        "UPDATE netops.example/change.apply path [east.example]",
        "UPDATE netops.example/change.apply path [hub.example east.example]",
        "UPDATE End-of-RIB",
        "UPDATE withdraw netops.example/change.apply",
        "NOTIFICATION 4/0 hold timer expired",
    ]


def test_nothing_in_the_golden_capture_is_malformed():
    assert fields(GOLDEN, "frame.number", only=PROBLEM) == []


# TCP cuts a stream wherever it likes


@pytest.mark.parametrize("size", [1, 7, 100, 10_000])
def test_messages_are_found_wherever_tcp_cuts_the_stream(tmp_path, size):
    stream = b"".join(OCTETS[name] for name in ORDER)
    write_pcap(
        tmp_path / "cut.pcap",
        [(50000, at, stream[at : at + size]) for at in range(0, len(stream), size)],
    )
    found = fields(tmp_path / "cut.pcap", "abrp.type", "abrp.length")
    for column, name in enumerate(("abrp.type", "abrp.length")):
        values = "|".join(row[column] for row in found if row[column]).split("|")
        assert values == [HEADERS[message][name] for message in ORDER]
    assert fields(tmp_path / "cut.pcap", "frame.number", only=PROBLEM) == []


def test_all_messages_of_one_segment_are_named_in_the_info_column(tmp_path):
    write_pcap(tmp_path / "two.pcap", [(50000, 0, OCTETS["open"] + OCTETS["keepalive"])])
    assert fields(tmp_path / "two.pcap", "_ws.col.info") == [
        ["OPEN east.example, customer, hold time 3 s, KEEPALIVE"]
    ]


# What does not fit


def test_every_kind_of_bad_header_is_malformed(tmp_path):
    headers = [
        "4143 01 04 0008 0000",
        "4142 02 04 0008 0000",
        "4142 01 04 0007 0000",
        "4142 01 02 4001 0000",
        "4142 01 04 0009 0000 00",
        "4142 01 00 0008 0000",
        "4142 01 05 0008 0000",
    ]
    write_pcap(
        tmp_path / "bad.pcap",
        [(50000 + number, 0, bytes.fromhex(text)) for number, text in enumerate(headers)],
    )
    found = fields(tmp_path / "bad.pcap", "frame.number", only="abrp.malformed")
    assert [row[0] for row in found] == [str(number + 1) for number in range(len(headers))]
    assert fields(tmp_path / "bad.pcap", "frame.number", only="_ws.lua.error") == []


def test_what_follows_a_bad_header_is_not_taken_for_more_messages(tmp_path):
    garbage = bytes.fromhex("4143") + OCTETS["open"][2:]
    write_pcap(tmp_path / "bad.pcap", [(50000, 0, garbage)])
    assert fields(tmp_path / "bad.pcap", "abrp.magic") == [["0x4143"]]


def test_the_text_of_the_expert_item_says_what_is_wrong(tmp_path):
    octets = OCTETS["update_hop_1"].replace(bytes.fromhex("8001002c"), bytes.fromhex("8009002c"))
    write_pcap(tmp_path / "bad.pcap", [(50000, 0, octets)])
    assert fields(tmp_path / "bad.pcap", "_ws.expert.message", "_ws.col.info") == [
        [
            "unknown critical attribute 9",
            "UPDATE [malformed: unknown critical attribute 9]",
        ]
    ]


def codec_refuses(octets):
    try:
        message = decode(octets)
        if isinstance(message, Update) and message.route:
            grant.parse(message.route.grant)
    except WireError, UnusableRoute, ValueError:
        return True
    return False


def test_both_decoders_draw_every_limit_where_the_spec_does(tmp_path):
    cases = list(edges())
    write_pcap(
        tmp_path / "edges.pcap",
        [(10_000 + number, 0, octets) for number, (_, octets, _) in enumerate(cases)],
    )
    marked = fields(tmp_path / "edges.pcap", "frame.number", only="abrp.malformed")
    marked = {int(row[0]) for row in marked}
    for number, (what, octets, malformed) in enumerate(cases, 1):
        assert codec_refuses(octets) is malformed, what
        assert (number in marked) is malformed, what
    assert fields(tmp_path / "edges.pcap", "frame.number", only="_ws.lua.error") == []


def test_both_decoders_agree_on_random_damage(tmp_path):
    random = Random(61179)
    both = Update(withdrawn=(AT_NOC.capability,), route=AT_NOC)
    originals = [encode(both), *(OCTETS[name] for name in ORDER if name != "keepalive")]
    messages = [damaged(whole, random) for whole in originals for _ in range(500)]
    write_pcap(
        tmp_path / "damaged.pcap",
        [(10_000 + number, 0, octets) for number, octets in enumerate(messages)],
    )
    refused = {number for number, octets in enumerate(messages, 1) if codec_refuses(octets)}
    marked = fields(tmp_path / "damaged.pcap", "frame.number", only="abrp.malformed")
    assert {int(row[0]) for row in marked} == refused
    assert len(refused) > 1000
    assert len(messages) - len(refused) > 500
    assert fields(tmp_path / "damaged.pcap", "frame.number", only="_ws.lua.error") == []
