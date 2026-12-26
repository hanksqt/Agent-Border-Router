"""The commands an operator types. Every phase adds its own."""

import base64
import re
import time

import pytest
from typer.testing import CliRunner

from abr.cli import app
from abr.crypto.grant import Grant, check, issue, parse
from abr.crypto.keys import KeyStore, load_private, new_key, public_bytes
from abr.names import Capability


@pytest.fixture
def abr():
    def run(*argv):
        return CliRunner().invoke(app, [str(a) for a in argv])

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
