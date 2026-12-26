"""The commands an operator types. Every phase adds its own."""

import base64
import json
import re
import threading
import time
from dataclasses import replace
from http.server import BaseHTTPRequestHandler
from socketserver import UnixStreamServer

import pytest
from typer.testing import CliRunner
from vectors import AT_NOC, DATA, OCTETS

from abr.cli import ADMIN_SOCKET, app
from abr.config import GatewayConfig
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


# The commands for a running gateway. How they work with a real one is in tests/local/test_admin.py


@pytest.fixture
def gateway(tmp_path, monkeypatch):
    """An admin API that gives one prepared answer, and remembers what it was asked."""

    class Api(BaseHTTPRequestHandler):
        def do_GET(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            self.server.asked.append((self.command, self.path, json.loads(body or "{}")))
            code, answer = self.server.answer
            answer = json.dumps(answer).encode() if isinstance(answer, dict) else answer
            self.send_response(code)
            self.send_header("Content-Length", str(len(answer)))
            self.end_headers()
            self.wfile.write(answer)

        do_POST = do_GET

        def log_message(self, *args):
            pass

    with UnixStreamServer(str(tmp_path / "admin.sock"), Api) as server:
        server.asked = []
        monkeypatch.setenv("ABR_ADMIN_SOCKET", str(tmp_path / "admin.sock"))
        thread = threading.Thread(target=server.serve_forever, args=(0.01,))
        thread.start()
        yield server
        server.shutdown()
        thread.join()


def route(name, via, path, preference, **more):
    return {
        "capability": f"netops.example/{name}",
        "via": f"{via}.example",
        "path": [f"{domain}.example" for domain in path],
        "preference": preference,
        "safe": False,
        "age": 4.9,
        "best": False,
        "blocked": False,
        "reason": None,
        "who": None,
        **more,
    }


ROUTES = [
    route("change.apply", "east", ["east"], 200, best=True),
    route("change.apply", "hub", ["east", "hub"], 100),
    route("change.apply.srlinux", "rogue", ["rogue"], 300, reason="grant_unknown_key"),
]
# As in Section 4.12 of the spec
SHOWN = """\
     Capability                           Via            Path (nearest first)      Pref  Safe  Age  Note
 *>  netops.example/change.apply          east.example   east.example              200   no    4 s
 *   netops.example/change.apply          hub.example    hub.example east.example  100   no    4 s
 !   netops.example/change.apply.srlinux  rogue.example  rogue.example                              grant_unknown_key
"""  # noqa: E501


def test_show_routes_looks_as_in_the_spec(abr, gateway):
    gateway.answer = 200, {"routes": ROUTES}
    assert abr("show", "routes").output == SHOWN
    assert gateway.asked == [("GET", "/routes", {})]


UNUSABLE = """\
     Capability                Via           Path (nearest first)  Pref  Safe  Age      Note
 -   netops.example/diag.path  hub.example   hub.example           100   yes   1:02:05  blocked
 !   netops.example/diag.path  west.example  west.example                               no_key (west.example)
"""  # noqa: E501


def test_show_routes_with_a_blocked_neighbor_a_bad_hop_and_a_safe_name(abr, gateway):
    routes = [
        route("diag.path", "hub", ["hub"], 100, blocked=True, safe=True, age=3725),
        route("diag.path", "west", ["west"], 200, reason="no_key", who="west.example"),
    ]
    gateway.answer = 200, {"routes": routes}
    assert abr("show", "routes").output == UNUSABLE


def test_show_routes_without_any(abr, gateway):
    gateway.answer = 200, {"routes": []}
    assert abr("show", "routes").output.split()[0] == "Capability"


GRANT = {
    "serial": 7,
    "not_before": 1_800_000_000,
    "not_after": 1_800_086_400,
    "namespace": "netops.example",
    "prefix": "change.apply",
    "max_extra": 1,
    "origin": "east.example",
    "key_id": "10ba682c8ad13513",
}


def detailed(checks, **more):
    return route("change.apply", "hub", ["east", "hub"], 100, **more) | {
        "directions": ["up", "down"],
        "lifetime": 60,
        "card_digest": "ab" * 32,
        "grant": GRANT,
        "checks": dict(zip(CHECKS, checks, strict=True)),
    }


CHECKS = [f"check_{number}" for number in range(1, 21)]


def test_show_route_prints_every_field_of_every_candidate(abr, gateway):
    refused = ["passed"] * 6 + ["off"] * 9 + ["failed"] + ["not reached"] * 4
    routes = [
        detailed(["passed"] * 20, blocked=True, safe=True),
        detailed(refused, reason="no_key", who="hub.example") | {"grant": None},
    ]
    gateway.answer = 200, {"routes": routes}
    assert (
        abr("show", "route", "netops.example/change.apply").output
        == f"""\
- via hub.example, blocked, preference 100, safe yes, age 4 s of 60 s
  path:         hub.example down, east.example up
  grant:        netops.example/change.apply
  extra labels: 1
  origin:       east.example
  valid from:   2027-01-15 08:00:00 UTC
  valid until:  2027-01-16 08:00:00 UTC
  serial:       7
  key id:       10ba682c8ad13513
  card digest:  {"ab" * 32}
  checks:       all passed

! via hub.example, preference 100, safe no, age 4 s of 60 s
  path:         hub.example down, east.example up
  grant:        malformed
  card digest:  {"ab" * 32}
  checks:       1 to 6 passed, 7 to 15 off, 16 check_16 failed, 17 to 20 not reached
"""
    )
    assert gateway.asked == [("GET", "/route/netops.example/change.apply", {})]


def test_show_route_does_not_ask_for_something_that_is_no_name(abr, gateway):
    done = abr("show", "route", "netops.example/x?y=/../catalog")
    assert (done.exit_code, gateway.asked) == (1, [])
    assert done.stderr.startswith("error: not a capability: ")


@pytest.mark.parametrize(
    ("seconds", "shown"),
    [(0.9, "0 s"), (119.9, "119 s"), (120, "0:02:00"), (90_061, "1 day, 1:01:01")],
)
def test_show_summary(abr, gateway, seconds, shown):
    numbers = {"received": 11, "sent": 22, "accepted": 3, "refused": 4}
    hub = {"domain": "hub.example", "local_role": "customer", "state": "established"}
    gateway.answer = (
        200,
        {"domain": "noc.example", "neighbors": [hub | numbers | {"seconds": seconds}]},
    )
    header, line = abr("show", "summary").output.splitlines()
    assert header.startswith("Neighbor     We are    State        For")
    assert line.split("  ", 3)[3].split() == [*shown.split(), "11", "22", "3", "4"]


@pytest.mark.parametrize(
    ("argv", "asked"),
    [
        (["drain"], ("/drain", {"capability": None})),
        (["undrain", "netops.example/x"], ("/undrain", {"capability": "netops.example/x"})),
        (["reload"], ("/reload", {})),
    ],
)
def test_what_changes_something_is_a_post(abr, gateway, argv, asked):
    gateway.answer = 200, {"capabilities": ["a.example/x", "b.example/y"]}
    prefix = "changed: " if argv == ["reload"] else ""
    assert abr(*argv).output == f"{prefix}a.example/x\n{prefix}b.example/y\n"
    assert gateway.asked == [("POST", *asked)]


def test_the_lab_switches_are_shown_as_they_are_typed(abr, gateway):
    switches = {"mode": "off", "leak_check": False, "imports": {"e.example": ["*"]}, "attack": None}
    gateway.answer = 200, switches
    shown = 'mode=off\nleak_check=false\nimports={"e.example": ["*"]}\nattack=null\n'
    assert abr("switch").output == shown
    assert abr("switch", *shown.splitlines()).output == shown
    assert gateway.asked == [("GET", "/lab", {}), ("POST", "/lab", switches)]


@pytest.mark.parametrize("argv", [["mode"], ["mode=off", "leak_check"], [""]])
def test_a_switch_needs_a_value(abr, gateway, argv):
    done = abr("switch", *argv)
    assert (done.exit_code, done.stderr) == (1, f"error: {argv[-1]!r} is not NAME=VALUE\n")
    assert gateway.asked == []


def test_attacks_begin_and_end(abr, gateway, monkeypatch):
    gateway.answer = 200, {}
    monkeypatch.setenv("ABR_LAB", "1")
    assert abr("attack", "H1").output == "H1 is on, until: abr attack stop\n"
    assert abr("attack", "stop").output == "no attack\n"
    asked = [("POST", "/lab", {"attack": kind}) for kind in ("H1", None)]
    assert gateway.asked == asked


@pytest.mark.parametrize("value", [None, "", "0", "yes"])
def test_no_attack_outside_the_lab(abr, gateway, monkeypatch, value):
    monkeypatch.delenv("ABR_LAB", raising=False)
    if value is not None:
        monkeypatch.setenv("ABR_LAB", value)
    done = abr("attack", "H1")
    assert (done.exit_code, done.stderr) == (
        1,
        "error: attacks need ABR_LAB=1 in the environment\n",
    )
    assert gateway.asked == []


@pytest.mark.parametrize(
    ("answer", "says"),
    [
        ((404, {"error": "no such thing"}), "error: no such thing\n"),
        (
            (500, b"Internal Server Error"),
            "error: the gateway could not do that, its own output says why\n",
        ),
    ],
)
def test_an_error_of_the_gateway_is_one_line(abr, gateway, answer, says):
    gateway.answer = answer
    done = abr("reload")
    assert (done.exit_code, done.stderr, done.stdout) == (1, says, "")


def test_the_socket_can_be_named_on_the_command_line(abr, gateway, monkeypatch):
    place = gateway.server_address
    monkeypatch.setenv("ABR_ADMIN_SOCKET", "/nowhere")
    gateway.answer = 200, {"capabilities": []}
    assert abr("reload", "--socket", place).output == "reloaded, the best routes are the same\n"


def test_without_a_name_it_is_the_socket_of_the_configuration():
    assert GatewayConfig.model_fields["admin_socket"].default == ADMIN_SOCKET
