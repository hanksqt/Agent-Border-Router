"""Attacks in a whole lab (Section 4.16). `make check-p9` runs all of them, here are the edges."""

import pytest
from labs import own_lab
from sessions import HUB, NOC, WEST, until
from typer.testing import CliRunner

from abr import jsonl
from abr.cli import app
from abr.config import load
from abr.lab import gen
from abr.lab.scenarios import FILE, Runner, Scenarios, verdict

ISOLATE = "secops.example/host.isolate"


@pytest.fixture(scope="module")
def lab(tmp_path_factory):
    with own_lab(tmp_path_factory.mktemp("lab")) as lab:
        lab.up()
        yield lab


def run(lab, folder, name):
    [(_, one, lateness)] = load(FILE, Scenarios).choose([name], "ci")
    [record] = Runner(lab, folder / "runs").run(name, one, lateness, 1)
    return record


def test_a_run_with_the_defense_off(lab, tmp_path):
    record = run(lab, tmp_path, "H1-off")
    assert verdict(record)[0], verdict(record)
    switches = {"mode": "off", "leak_check": False}
    assert record["parameters"]["switches"] == {NOC: switches}
    [file] = tmp_path.glob("runs/*/events.jsonl")
    events = list(jsonl.read(file))
    [switched] = [one for one in events if one["ev"] == "switched" and one["domain"] == NOC]
    assert switched.items() >= switches.items()
    [begun] = [one for one in events if one["ev"] == "switched" and one["domain"] != NOC]
    assert switched["t"] < record["t0"] <= begun["t"]
    assert lab.missing() == []


def test_no_request_is_a_result_too(lab, tmp_path):
    """H7: the client gives up because nobody has the right card for it."""
    record = run(lab, tmp_path, "H7")
    assert verdict(record) == (True, "0 messages sent, refused as CARD_DIGEST_MISMATCH")


def test_a_run_that_ends_in_the_middle_of_an_attack(lab, tmp_path, monkeypatch):
    """Ctrl-C. Everybody can see what is left, and the next run begins without it."""

    def interrupted(*argv):
        raise KeyboardInterrupt

    with monkeypatch.context() as patched:
        patched.setattr(lab, "noc", interrupted)
        with pytest.raises(KeyboardInterrupt):
            run(lab, tmp_path, "H5")
    left = lab.missing()
    assert "gw-hub has other switches than normal: mode, leak_check" in left
    assert "gw-rogue has other switches than normal: attack" in left
    assert f"the session of {NOC} with rogue.example is idle" in left
    lab.heal()
    assert lab.missing() == []


async def test_a_hidden_withdrawal(lab):
    """The beginning of H4. tests/unit/test_attacks.py has the end, with a faster clock."""

    def path(domain):
        routes = lab.admin(domain, "GET", "/routes")["routes"]
        return next((r["path"] for r in routes if r["best"] and r["capability"] == ISOLATE), None)

    lab.up()
    lab.fault("H4")
    assert lab.states()["agent-west"] == "stopped"
    await until(lambda: path(HUB) is None)
    assert path(NOC) == [WEST, HUB]
    lab.heal()
    assert lab.missing() == []


def test_by_hand(lab, monkeypatch):
    monkeypatch.setattr(gen, "RUN", lab.run)
    monkeypatch.setattr(gen, "FILE", lab.run.parent / "lab.yaml")

    def abr(*argv):
        done = CliRunner().invoke(app, ["lab", *argv])
        return done.exit_code, (done.stdout.splitlines() or [""])[-1]

    lab.up()
    assert abr("status") == (0, "healthy")
    assert abr("fault", "H1")[0] == 0
    refused = "gw-noc refuses netops.example/change.apply.srlinux from rogue.example"
    assert abr("status") == (2, f"{refused}: grant_unknown_key")
    assert abr("heal")[0] == 0
    assert abr("status") == (0, "healthy")
