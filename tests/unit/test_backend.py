"""What the lab says about itself, without a single process (Section 4.5)."""

from typing import get_args

import pytest
from sessions import EAST, HUB, NOC, WEST

from abr import LabNotReady
from abr.config import Attack
from abr.lab import backend, gen
from abr.lab.backend import LocalBackend

ROGUE = "rogue.example"
APPLY, DIAG = "netops.example/change.apply", "netops.example/diag.path"
LOOKUP, ISOLATE = "secops.example/ioc.lookup", "secops.example/host.isolate"
BEST = {APPLY: [EAST], DIAG: [HUB], LOOKUP: [HUB], ISOLATE: [WEST, HUB]}  # as in the admin API


class Canned(LocalBackend):
    """Every role runs, and the gateways answer what the test wants."""

    def __init__(self, tmp_path, best, idle=(), switches=None, refused=()):
        super().__init__(gen.FILE, tmp_path)
        self.best, self.idle, self.asked = best, idle, []
        self.switches, self.refused = switches or {}, refused

    def states(self):
        return dict.fromkeys(self.roles, "running")

    def admin(self, domain, method, path, /, **body):
        self.asked.append((domain, method, path, body))
        if path == "/summary":
            state = {True: "idle", False: "established"}
            others = self.lab.roles(domain)
            ends = [{"domain": one, "state": state[(domain, one) in self.idle]} for one in others]
            return {"domain": domain, "neighbors": ends, "lab": self.switches.get(domain, {})}
        routes = [route(name, path, best=True) for name, path in self.best.items()]
        return {"routes": [*routes, route(APPLY, [EAST, HUB]), *self.refused]}


def route(name, path, *, best=False, reason=None):
    """As in GET /routes, only shorter."""
    return {"capability": name, "via": path[-1], "path": path, "best": best, "reason": reason}


@pytest.mark.parametrize(
    ("best", "idle", "missing"),
    [
        (BEST, (), []),
        (BEST, {(NOC, EAST)}, [f"the session of {NOC} with {EAST} is idle"]),
        (BEST | {APPLY: [EAST, HUB]}, (), [f"gw-noc reaches {APPLY} over {HUB} {EAST}"]),
        (BEST | {"x.example/y": [HUB]}, (), [f"gw-noc reaches x.example/y over {HUB}"]),
        (
            {APPLY: [EAST], DIAG: [HUB]},
            (),
            [f"gw-noc has no route for {n}" for n in (ISOLATE, LOOKUP)],
        ),
    ],
)
def test_what_is_missing(tmp_path, best, idle, missing):
    assert Canned(tmp_path, best, idle).missing() == missing


def test_what_an_attack_has_left(tmp_path):
    """The best routes can be the right ones although a gateway still lies or checks nothing."""
    lie = route(f"{APPLY}.srlinux", [ROGUE], reason="grant_unknown_key")
    switches = {HUB: {"attack": "H4"}, NOC: {"mode": "off", "leak_check": False}}
    assert Canned(tmp_path, BEST, switches=switches, refused=[lie]).missing() == [
        "gw-noc has other switches than normal: mode, leak_check",
        "gw-hub has other switches than normal: attack",
        f"gw-noc refuses {APPLY}.srlinux from {ROGUE}: grant_unknown_key",
    ]


def test_every_attack_is_a_fault(tmp_path):
    lab = Canned(tmp_path, BEST, refused=[route(APPLY, [ROGUE], reason="origin_mismatch")])
    for kind in get_args(Attack.__value__):
        if kind != "H4":  # that one also kills an agent
            lab.asked.clear()
            lab.fault(kind)
            attacker = HUB if kind == "H7" else ROGUE
            assert lab.asked[0] == (attacker, "POST", "/lab", {"attack": kind})
    assert "H4" in lab.faults()


def test_many_names_are_announced_by_both(tmp_path):
    lab = Canned(tmp_path, BEST)
    lab.fault("C1")
    asked = sorted(lab.asked, key=lambda one: one[0])
    assert asked == [(domain, "POST", "/lab", {"extra": 1000}) for domain in (EAST, WEST)]


def test_the_command_lines_of_both_clients(tmp_path):
    lab = LocalBackend(gen.FILE, tmp_path)
    assert lab.noc("load", APPLY)[-5:] == [
        *("noc", "load", APPLY),
        *("--config", f"{tmp_path}/local/noc/client.yaml"),
    ]
    assert lab.straight("load", APPLY)[-6:] == [
        *("noc", "load", APPLY, "--straight"),
        *("--config", f"{tmp_path}/local/east/straight.yaml"),
    ]


def test_a_lie_that_never_arrives(tmp_path, monkeypatch):
    """A run would show no request at agent-rogue, and that looks like a defense."""
    monkeypatch.setattr(backend, "READY", 0.1)
    with pytest.raises(LabNotReady, match="after 0 s: gw-noc has heard nothing from rogue.example"):
        Canned(tmp_path, BEST).fault("H1")
    Canned(tmp_path, BEST).fault("H0")  # there is none


def test_a_lab_that_never_gets_healthy(tmp_path, monkeypatch):
    monkeypatch.setattr(backend, "READY", 0.1)
    with pytest.raises(
        LabNotReady, match=f"after 0 s: gw-noc reaches {DIAG} over {WEST}, gw-noc h"
    ):
        lab = Canned(tmp_path, {APPLY: [EAST], DIAG: [WEST], ISOLATE: [WEST, HUB]})
        lab.wait(lab.roles, lab.missing)


def test_an_old_copy_that_nobody_can_read(tmp_path):
    """It comes from another version. Stopping and generating have to work all the same."""
    (tmp_path / "lab").mkdir()
    (tmp_path / "lab/lab.yaml").write_text("domains: {}")
    assert len(LocalBackend(gen.FILE, tmp_path).roles) == 10


def test_without_coredns(tmp_path, monkeypatch):
    monkeypatch.setattr(backend, "COREDNS", tmp_path / "coredns")
    gen.generate(gen.FILE, tmp_path)
    with pytest.raises(LabNotReady, match="vendor/coredns is missing, run make tools-coredns"):
        LocalBackend(gen.FILE, tmp_path).up()
