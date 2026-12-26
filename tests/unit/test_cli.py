"""The commands an operator types. Every phase adds its own."""

import base64
import re
import time
from dataclasses import replace

import pytest
from typer.testing import CliRunner
from vectors import AT_NOC, DATA, OCTETS

from abr.cli import app
from abr.crypto.grant import Grant, check, issue, parse
from abr.crypto.keys import KeyStore, load_private, new_key, public_bytes
from abr.names import Capability
from abr.wire.codec import encode
from abr.wire.messages import Notification, Update


@pytest.fixture
def abr():
    def run(*argv, stdin=None):
        return CliRunner().invoke(app, [str(a) for a in argv], input=stdin)

    return run


def test_key_new_writes_the_private_key_and_prints_the_public_one(abr, tmp_path):
    done = abr("key", "new", tmp_path / "domain.key")
    key = load_private(tmp_path / "domain.key")
    assert done.exit_code == 0
    assert base64.b64encode(public_bytes(key)).decode() in done.output
    assert base64.b64encode(key.private_bytes_raw()).decode() not in done.output


def test_key_new_refuses_to_overwrite_a_key(abr, tmp_path):
    abr("key", "new", tmp_path / "domain.key")
    before = (tmp_path / "domain.key").read_bytes()
    done = abr("key", "new", tmp_path / "domain.key")
    assert done.exit_code == 1
    assert "exists" in done.output.lower()
    assert (tmp_path / "domain.key").read_bytes() == before


def test_an_issued_grant_is_accepted_by_a_gateway_that_knows_the_key(abr, tmp_path):
    abr("key", "new", tmp_path / "ns.key")
    done = abr(
        *("grant", "issue", "netops.example/change.apply", "east.example"),
        *("--key", tmp_path / "ns.key", "--out", tmp_path / "change.grant", "--max-extra", 1),
    )
    assert done.exit_code == 0, done.output
    public = public_bytes(load_private(tmp_path / "ns.key"))
    blob = (tmp_path / "change.grant").read_bytes()
    keys = KeyStore(domains={}, anchors={"netops.example": [public]})
    wanted = Capability.parse("netops.example/change.apply.srlinux")
    assert check(blob, wanted, "east.example", keys, time.time()) is None
    assert 23.9 * 3600 < parse(blob).not_after - time.time() <= 24 * 3600


def test_a_whole_namespace_is_granted_with_a_slash_at_the_end(abr, tmp_path):
    abr("key", "new", tmp_path / "ns.key")
    abr(
        *("grant", "issue", "netops.example/", "east.example"),
        *("--key", tmp_path / "ns.key", "--out", tmp_path / "all.grant", "--max-extra", 8),
    )
    assert parse((tmp_path / "all.grant").read_bytes()).prefix == ""


def test_grant_show_prints_every_field(abr, tmp_path):
    abr("key", "new", tmp_path / "ns.key")
    abr(
        *("grant", "issue", "netops.example/change.apply", "east.example", "--serial", 7),
        *("--key", tmp_path / "ns.key", "--out", tmp_path / "change.grant"),
    )
    done = abr("grant", "show", tmp_path / "change.grant")
    assert done.exit_code == 0
    fields = dict(re.findall(r"^(\S[^:]*): +(.+)$", done.output, re.M))
    assert fields["capability"] == "netops.example/change.apply"
    assert fields["extra labels"] == "0"
    assert fields["origin"] == "east.example"
    assert fields["serial"] == "7"
    assert "not checked" in fields["signature"]


def test_grant_show_survives_times_that_no_calendar_has(abr, tmp_path):
    forever = Grant(1, 0, 2**64 - 1, "netops.example", "change", 0, "east.example")
    (tmp_path / "forever.grant").write_bytes(issue(new_key(), forever))
    done = abr("grant", "show", tmp_path / "forever.grant")
    assert done.exit_code == 0
    assert "18446744073709551615" in done.output


# Section 3.27 as an operator sees it


def test_decode_prints_every_field_of_a_route_and_the_path_with_the_origin_first(abr):
    signature_1 = DATA["intermediate"]["signature_1"]
    signature_2 = DATA["intermediate"]["signature_2"]
    done = abr("decode", OCTETS["update_hops_1_2"].hex())
    assert done.exit_code == 0, done.output
    assert done.output.splitlines() == [
        "UPDATE, 406 octets",
        "  withdrawn:    none",
        "  capability:   netops.example/change.apply",
        "  issued:       2027-01-15 08:00:00 UTC, 1800000000000 ms",
        "  lifetime:     60 s",
        "  safe:         no",
        "  card digest:  8367cd66fdd136bba8ba23f8805bb050dd6289401c8ec3b0be44a3c233eef90d",
        "  path:         origin first",
        "    1. east.example up",
        "       key id 34750f98bd59fcfc",
        f"       signature {signature_1}",
        "    2. hub.example down",
        "       key id b62e867fa2f33afe",
        f"       signature {signature_2}",
        "  grant:        140 octets",
        "    capability:   netops.example/change.apply",
        "    extra labels: 1",
        "    origin:       east.example",
        "    valid from:   2027-01-15 05:13:20 UTC",
        "    valid until:  2027-01-16 09:00:00 UTC",
        "    serial:       1",
        f"    key id:       {DATA['keys']['netops.example']['key_id']}",
        "    signature:    not checked, that takes the trust anchor of the namespace",
    ]


@pytest.mark.parametrize(
    ("name", "lines"),
    [
        ("keepalive", ["KEEPALIVE, 8 octets"]),
        ("end_of_rib", ["UPDATE, 11 octets", "  End-of-RIB"]),
        (
            "open",
            [
                "OPEN, 46 octets",
                "  domain:       east.example",
                "  role:         3, customer of the receiver",
                "  hold time:    3 s",
                "  boot id:      0001020304050607",
                "  software:     'abr/0.1.0'",
            ],
        ),
        (
            "notification",
            [
                "NOTIFICATION, 28 octets",
                "  code:         4",
                "  subcode:      0",
                "  text:         'hold timer expired'",
            ],
        ),
        (
            "withdraw",
            [
                "UPDATE, 39 octets",
                "  withdrawn:    netops.example/change.apply",
                "  capability:   none",
            ],
        ),
    ],
)
def test_decode_prints_the_other_messages(abr, name, lines):
    done = abr("decode", OCTETS[name].hex())
    assert done.exit_code == 0, done.output
    assert done.output.splitlines() == lines


@pytest.mark.parametrize("argv", [("decode",), ("decode", "-")])
def test_decode_reads_several_messages_from_standard_input(abr, argv):
    text = f"{OCTETS['keepalive'].hex(' ')}\n{OCTETS['open'].hex()}\n"
    done = abr(*argv, stdin=text)
    assert done.exit_code == 0, done.output
    assert re.findall(r"^\S+", done.output, re.M) == ["KEEPALIVE,", "OPEN,"]


def test_decode_never_sends_control_characters_of_a_neighbor_to_the_terminal(abr):
    evil = encode(Notification(6, 2, "\x1b[2Jgone\n  code: 0"))
    done = abr("decode", evil.hex())
    assert "\x1b" not in done.output
    assert len(done.output.splitlines()) == 4


def test_decode_shows_a_route_with_a_damaged_grant(abr):
    done = abr("decode", encode(Update(route=replace(AT_NOC, grant=b"\x01"))).hex())
    assert done.exit_code == 0
    assert "  grant:        1 octets, malformed" in done.output.splitlines()


@pytest.mark.parametrize(
    ("octets", "says"),
    [
        ("", "no octets"),
        ("41420", "hex"),
        ("zz", "hex"),
        ("4142", "header"),
        ("4143010400080000", "1/1"),
        ("41420104000800004142", "header"),
        ("4142010200640000", "100"),
        (OCTETS["update_hop_1"].hex().replace("8001002c", "8009002c"), "critical attribute 9"),
    ],
)
def test_decode_says_in_one_line_what_is_wrong(abr, octets, says):
    done = abr("decode", "-", stdin=octets)
    assert done.exit_code == 1
    last = done.output.splitlines()[-1]
    assert last.startswith("error: ")
    assert says in last
    assert isinstance(done.exception, SystemExit)


@pytest.mark.parametrize(
    "argv",
    [
        ("grant", "issue", "netops.example/Change", "east.example"),
        ("grant", "issue", "netops.example/change", "east"),
        ("grant", "issue", "netops.example", "east.example"),  # not a way to grant everything
        ("grant", "issue", "netops.example/change", "east.example", "--hours", "-1"),
        ("grant", "show", "missing.grant"),
        ("grant", "show", "ns.key"),
        ("key", "new", "no/such/folder/domain.key"),
    ],
)
def test_wrong_input_gives_one_line_and_exit_code_1_or_2(abr, tmp_path, monkeypatch, argv):
    monkeypatch.chdir(tmp_path)
    abr("key", "new", "ns.key")
    extra = ("--key", "ns.key", "--out", "x.grant") if argv[1] == "issue" else ()
    done = abr(*argv, *extra)
    assert done.exit_code in (1, 2)
    assert "Traceback" not in done.output
    assert done.exception is None or isinstance(done.exception, SystemExit)
    assert not (tmp_path / "x.grant").exists()
