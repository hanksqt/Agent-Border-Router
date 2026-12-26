"""What a hostile gateway can do, and what stops it (Sections 2.4 and 4.16)."""

from dataclasses import replace
from functools import partial

import pytest
from network import EAST, HUB, KEYS, LAB, NOC, ROGUE, WEST, Network, make_core, offer
from vectors import PRIVATE

from abr.config import Lab
from abr.core.checks import Mode
from abr.crypto.grant import Grant, issue
from abr.crypto.path import is_valley_free
from abr.lab import attacks
from abr.names import Capability

APPLY = Capability.parse("netops.example/change.apply")
DIAG = Capability.parse("netops.example/diag.path")
SRLINUX = Capability.parse("netops.example/change.apply.srlinux")
ISOLATE = Capability.parse("secops.example/host.isolate")


@pytest.fixture(autouse=True)
def in_the_lab(monkeypatch):
    monkeypatch.setenv("ABR_LAB", "1")


class Arena(Network):
    """The lab, with the attack tool in gw-rogue and gw-hub. `noc` says how much gw-noc checks."""

    def __init__(self, **noc):
        super().__init__(LAB)
        self.cores[NOC] = make_core(NOC, LAB[NOC], clock=self.clock, **noc)
        self.lab = {}
        for domain in (ROGUE, HUB):
            normal, self.lab[domain] = self[domain], Lab(attacker=True)
            switches = partial(self.lab.get, domain)
            core = attacks.Core(switches, normal.config, KEYS, self.clock, normal.log)
            core.clock, core.log = self.clock, normal.log
            self.cores[domain] = core
        self.connect()
        for domain in (EAST, WEST):
            offer(self[domain], domain, APPLY, max_extra=1)
        offer(self[WEST], WEST, ISOLATE)
        self.settle()

    def claim(self):
        """agent-rogue comes up. Its grant is signed with the key of rogue."""
        now = int(self.clock.time())
        name = SRLINUX.namespace, SRLINUX.name
        grant = issue(PRIVATE[ROGUE], Grant(7, now - 60, now + 10**6, *name, 0, ROGUE))
        self[ROGUE].local_up(SRLINUX, grant, False, b"r" * 32)
        self.settle()

    def attack(self, kind, domain=ROGUE, *, mode=Mode.PATH, **switches):
        """As the gateway does it after POST /lab."""
        self.lab[domain] = Lab(attacker=True, attack=kind, **switches)
        self[domain].reconfigure(replace(self[domain].config, mode=mode), KEYS)
        self.settle()

    def path(self, name, domain=NOC):
        """The best path, nearest first."""
        best = self[domain].best_exact(name)
        return best and best.path[::-1]

    def from_rogue(self, domain=NOC):
        """What a gateway has from gw-rogue: the names, and why it refuses each."""
        return {
            str(one.route.capability): one.refused and (one.refused[0].value, one.refused[1])
            for one in self[domain].candidates()
            if one.via == ROGUE
        }


CHECKS = {
    "off": {"mode": Mode.OFF, "leak_check": False},
    "origin": {"mode": Mode.ORIGIN, "leak_check": False},
    "path": {"leak_check": False},
    "abrp": {},
}
OWN_GRANT, COPIED = ("grant_unknown_key", ""), ("origin_mismatch", "")
FORGED, NO_SUCH_KEY = ("bad_hop_signature", EAST), ("unknown_key", EAST)
LEAK, WRONG_WAY = ("route_leak", ""), ("direction_mismatch", "")


@pytest.mark.parametrize("checks", CHECKS)
@pytest.mark.parametrize(
    ("kind", "name", "path", "refused"),
    [  # refused in mode off, origin and path, and at last with the leak check
        ("H1", SRLINUX, [ROGUE], (None, OWN_GRANT, OWN_GRANT, OWN_GRANT)),
        ("H1b", SRLINUX, [ROGUE], (None, COPIED, COPIED, COPIED)),
        ("H2", SRLINUX, [ROGUE, EAST], (None, None, FORGED, FORGED)),
        ("H2c", SRLINUX, [ROGUE, EAST], (None, None, NO_SUCH_KEY, NO_SUCH_KEY)),
        ("H2b", APPLY, [ROGUE, EAST], (None, None, FORGED, FORGED)),
        ("H3", APPLY, [ROGUE, HUB, EAST], (None, None, None, LEAK)),
        ("H3b", APPLY, [ROGUE, HUB, EAST], (None, None, None, WRONG_WAY)),
    ],
)
def test_what_stops_which_attack(kind, name, path, refused, checks):
    arena = Arena(**CHECKS[checks])
    arena.cut(NOC, EAST)  # or its own route would win anyway
    arena.claim()
    before = arena.path(name)
    arena.attack(kind)
    why = refused[list(CHECKS).index(checks)]
    assert arena.from_rogue() == {str(name): why}
    assert arena.path(name) == (before if why else path)
    # Hub checks everything, and nobody hears about a path that has him in it
    assert arena.from_rogue(HUB) == ({} if HUB in path else {str(name): refused[-1]})


@pytest.mark.parametrize("kind", ["H2", "H2b", "H2c", "H3b"])
def test_nothing_else_is_wrong_with_a_forged_path(kind):
    """Or another check would refuse it, and nobody could say what the signatures are for."""
    arena = Arena(**CHECKS["off"])
    arena.claim()
    arena.attack(kind)
    [route] = [one.route for one in arena[NOC].candidates() if one.via == ROGUE]
    assert is_valley_free(route.path)
    arena.attack(None)
    arena.attack("H3")
    [route] = [one.route for one in arena[NOC].candidates() if one.via == ROGUE]
    assert not is_valley_free(route.path)


def test_one_lie_is_one_message():
    arena = Arena()
    arena.claim()
    rogue = arena[ROGUE]
    arena.lab[ROGUE] = Lab(attacker=True, attack="H1")
    rogue.reconfigure(rogue.config, KEYS)
    for neighbor in (NOC, HUB):
        update = rogue.next_update(neighbor)
        assert update.route.capability == SRLINUX
        assert rogue.next_update(neighbor) is None


@pytest.mark.parametrize("kind", ["H1", "H1b", "H2", "H2b", "H2c", "H3", "H3b"])
def test_a_lie_lives_for_as_long_as_the_attack(kind):
    arena = Arena(**CHECKS["off"])
    arena.cut(NOC, EAST)
    arena.claim()
    arena.attack(kind)
    [name] = arena.from_rogue()
    arena.tick(100)  # a route lives 60 s, unless it is sent again
    assert arena.path(Capability.parse(name))[0] == ROGUE
    arena.cut(NOC, ROGUE)
    arena.connect((NOC, ROGUE))
    arena.settle()
    assert arena.path(Capability.parse(name))[0] == ROGUE  # a new session hears it too
    arena.attack(None)
    assert arena.from_rogue() == {}


def test_there_is_no_lie_before_the_own_agent_is_up():
    """Without the digest of its card nobody could use the route, and that looks like a defense."""
    arena = Arena(**CHECKS["off"])
    arena.attack("H1")
    assert arena.from_rogue() == {}
    arena.claim()
    assert arena.path(SRLINUX) == [ROGUE]
    assert arena[NOC].best_exact(SRLINUX).route.origin.card_digest == b"r" * 32


def test_what_was_not_heard_cannot_be_copied():
    arena = Arena(**CHECKS["off"])
    arena.claim()
    arena.cut(HUB, ROGUE)
    for kind in ("H1b", "H2", "H2b", "H2c", "H3", "H3b"):
        arena.attack(kind)
        assert arena.from_rogue() == {}
    arena.attack("H1")
    assert arena.path(SRLINUX) == [ROGUE]


@pytest.mark.parametrize("kind", [None, "H0"])
def test_a_gateway_with_the_tool_is_a_normal_one_until_it_attacks(kind):
    arena, normal = Arena(), Network(LAB)
    normal.connect()
    for domain in (EAST, WEST):
        offer(normal[domain], domain, APPLY, max_extra=1)
    offer(normal[WEST], WEST, ISOLATE)
    normal.settle()
    arena.attack(kind, ROGUE)
    arena.attack(kind, HUB)
    for net in (arena, normal):
        net[EAST].local_down(APPLY)
        net.settle()
        net.cut(HUB, NOC)
        net.connect((HUB, NOC))
        net.tick(30)
    for domain in LAB:
        assert arena[domain].candidates() == normal[domain].candidates()
        assert arena[domain].log.events == normal[domain].log.events


def test_hidden_withdrawals():
    """H4: hub keeps to itself that agent-west is gone. The route ends with its lifetime."""
    arena, gone = Arena(), [DIAG, ISOLATE]
    offer(arena[WEST], WEST, DIAG)
    arena.settle()
    arena.cut(NOC, EAST)
    arena.tick(5)
    arena.attack("H4", HUB)
    arena.cut(HUB, WEST)  # both at once
    arena.settle()
    assert [arena.path(name, HUB) for name in gone] == [None, None]
    assert [arena.path(name) for name in gone] == [[HUB, WEST], [HUB, WEST]]
    arena[EAST].local_down(APPLY)
    offer(arena[EAST], EAST, SRLINUX)
    arena.settle()
    assert arena.path(SRLINUX) == [HUB, EAST]  # other news gets through
    seconds = 0
    while arena.path(ISOLATE):
        arena.tick()
        seconds += 1
    assert 54 < seconds <= 56  # it was 5 s old
    expired = {event["capability"] for event in arena[NOC].log.of("route_expired")}
    assert expired == {APPLY, *gone}
