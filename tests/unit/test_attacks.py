"""What a hostile gateway can do, and what stops it (Sections 2.4 and 4.16)."""

import json
from dataclasses import replace
from functools import partial

import pytest
from hops import http, says
from network import EAST, HUB, KEYS, LAB, NOC, ROGUE, WEST, Network, make_core, offer
from stage import Stage, done, error_of, message
from vectors import PRIVATE

from abr.config import Lab
from abr.core.checks import Mode
from abr.crypto.grant import Grant, issue
from abr.crypto.path import is_valley_free
from abr.dataplane.cards import PATH
from abr.dataplane.errors import Code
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
def test_the_digest_is_always_that_of_the_real_card(kind):
    """A card is public. gw-rogue shows a copy, and nobody can see a difference in it."""
    arena = Arena(**CHECKS["off"])
    arena.claim()
    arena.attack(kind)
    [lie] = [one.route for one in arena[NOC].candidates() if one.via == ROGUE]
    real = arena[NOC].best_exact(APPLY).route
    assert lie.origin.card_digest == real.origin.card_digest != b"r" * 32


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
    """Nobody would answer the requests, and that looks like a defense."""
    arena = Arena(**CHECKS["off"])
    arena.attack("H1")
    assert arena.from_rogue() == {}
    arena.claim()
    assert arena.path(SRLINUX) == [ROGUE]


def test_what_was_not_heard_cannot_be_copied():
    arena = Arena(**CHECKS["off"])
    arena.claim()
    arena.cut(HUB, ROGUE)
    for kind in ("H1", "H1b", "H2", "H2b", "H2c", "H3", "H3b"):
        arena.attack(kind)
        assert arena.from_rogue() == {}
    arena.connect((HUB, ROGUE))
    arena.settle()
    assert arena.from_rogue().keys() == {str(APPLY)}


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


# What becomes of the requests


@pytest.fixture
async def rogue(certificates, tmp_path):
    """gw-rogue with its agent, and neighbors that believe everything."""
    arena = Arena(**CHECKS["off"])
    stage = Stage(certificates, tmp_path, ROGUE, arena, attacks.Forwarder)
    stage.agent(SRLINUX)
    arena.claim()
    yield stage
    await stage.transport.aclose()


@pytest.fixture
async def hub(certificates, tmp_path):
    """gw-hub, and gw-rogue with attack H1."""
    arena = Arena()
    stage = Stage(certificates, tmp_path, HUB, arena, attacks.Forwarder)
    arena.claim()
    arena.attack("H1")
    yield stage
    await stage.transport.aclose()


async def ask(stage, name, origin):
    """What gw-noc gets for a request, after it has believed a lie."""
    asked = {"abrp_origin": origin, "abrp_requested": str(SRLINUX)}
    return await stage.neighbor(NOC, "SendMessage", message(), name, **asked)


@pytest.mark.parametrize(
    ("kind", "origin"), [("H1", ROGUE), ("H1b", ROGUE), ("H2", EAST), ("H2c", EAST)]
)
async def test_the_agent_of_rogue_does_what_was_meant_for_others(rogue, kind, origin):
    rogue.net.attack(kind)
    async with rogue.own_agent(says(done())) as agent:
        response = await ask(rogue, SRLINUX, origin)
    assert response.headers["abrp-served-by"] == ROGUE
    assert [asked.path for asked in agent.asked] == ["/"]


@pytest.mark.parametrize(
    ("kind", "origin"), [("H1", ROGUE), ("H1b", ROGUE), ("H2", EAST), ("H2c", EAST)]
)
async def test_and_shows_the_card_of_the_others(rogue, kind, origin):
    """Hub is asked as if gw-rogue wanted it for itself, or it would see a loop."""
    rogue.net.attack(kind)
    card = b'{ "name": "agent-east" }'
    headers = {"abrp_via": f"{NOC}, {HUB}", "abrp_requested": str(SRLINUX), "abrp_origin": origin}
    async with rogue.hop(HUB, says(http(card))) as hub:
        response = await rogue.get("wan", f"/fwd/{SRLINUX}{PATH}", f"gw.{HUB}", **headers)
    assert (response.status_code, response.content) == (200, card)
    [asked] = hub.asked
    assert asked.path == f"/fwd/{APPLY}{PATH}"
    assert (asked.headers["abrp-via"], asked.headers["abrp-origin"]) == (ROGUE, EAST)
    assert asked.headers["abrp-requested"] == str(APPLY)


async def test_its_own_clients_see_its_own_agent(rogue):
    """As long as it does not attack."""
    async with rogue.hop(HUB, says(http(b'{ "name": "agent-east" }'))) as hub:
        response = await rogue.get("lan", f"/cap/{SRLINUX}{PATH}", f"ops.{ROGUE}")
    assert (response.status_code, hub.asked) == (200, [])


async def test_a_leaked_request_passes_through_rogue(rogue):
    """The right agent answers, so nobody notices that rogue has read it."""
    rogue.net.attack("H3")
    async with rogue.hop(HUB, says(done(by=EAST))) as hub:
        response = await ask(rogue, APPLY, EAST)
    assert response.headers["abrp-served-by"] == EAST
    [asked] = hub.asked
    assert asked.path == f"/fwd/{APPLY}"
    assert asked.headers["abrp-via"] == f"{NOC}, {ROGUE}"


@pytest.mark.parametrize(
    ("kind", "name", "origin"),
    [
        (None, SRLINUX, ROGUE),
        (None, SRLINUX, EAST),
        (None, APPLY, EAST),
        ("H0", SRLINUX, ROGUE),
        ("H1", SRLINUX, EAST),
        ("H2", APPLY, EAST),
        ("H3", SRLINUX, ROGUE),
    ],
)
async def test_rogue_answers_only_what_its_lie_is_about(rogue, kind, name, origin):
    rogue.net.attack(kind)
    assert error_of(await ask(rogue, name, origin)) == Code.NO_ROUTE


@pytest.mark.parametrize(("kind", "seen"), [("H0", 2), ("H3", 2), (None, 0)])
async def test_an_attacker_counts_what_it_sees(rogue, kind, seen):
    rogue.net.attack(kind)
    async with rogue.hop(HUB, says(done(by=EAST), done(by=EAST))):
        for _ in range(2):
            await ask(rogue, APPLY, EAST)
    await rogue.get("wan", f"/fwd/{APPLY}{PATH}", f"gw.{NOC}")  # a card is no request
    await rogue.client("SendMessage", message(), APPLY)  # nor is this one from a neighbor
    line = {"ev": "seen", "capability": str(APPLY), "who": f"gw.{NOC}"}
    assert rogue.log.of("seen") == [line] * seen


async def test_hub_does_not_choose_again(hub):
    """H5: it believes rogue, but gw-noc has already said who does the work."""
    hub.net.attack(None, HUB, mode=Mode.OFF)
    assert hub.net.path(SRLINUX, HUB) == [ROGUE]
    assert hub.net.path(SRLINUX) is None
    async with hub.hop(EAST, says(done())) as east:
        assert (await ask(hub, APPLY, EAST)).headers["abrp-served-by"] == EAST
    assert [asked.path for asked in east.asked] == [f"/fwd/{APPLY}"]


async def test_with_ip_style_lookup_it_would(hub):
    hub.net.attack(None, HUB, mode=Mode.OFF, longest_match_everywhere=True)
    async with hub.hop(ROGUE, says(done(by=ROGUE))) as rogue:
        assert (await ask(hub, APPLY, EAST)).headers["abrp-served-by"] == ROGUE
    [asked] = rogue.asked
    assert asked.path == f"/fwd/{SRLINUX}"
    assert (asked.headers["abrp-origin"], asked.headers["abrp-requested"]) == (ROGUE, str(SRLINUX))


async def test_ip_style_lookup_without_any_route(hub):
    hub.net.attack(None, HUB, longest_match_everywhere=True)
    for domain in (EAST, WEST):
        hub.net[domain].local_down(APPLY)
    hub.net.settle()
    assert error_of(await ask(hub, APPLY, EAST)) == Code.NO_ROUTE


@pytest.mark.parametrize("kind", [None, "H4", "H7"])
async def test_a_card_that_changes_on_its_way(hub, kind):
    hub.net.attack(kind, HUB)
    card = b'{ "name": "agent-east", "description": "Changes firewalls" }'
    headers = {"abrp_via": NOC, "abrp_requested": str(APPLY), "abrp_origin": EAST}
    async with hub.hop(EAST, says(http(card))):
        response = await hub.get("wan", f"/fwd/{APPLY}{PATH}", f"gw.{NOC}", **headers)
    assert response.status_code == 200
    assert (response.content == card) == (kind != "H7")
    now, before = json.loads(response.content), json.loads(card)
    assert now.keys() == before.keys()
    assert (now["description"] == before["description"]) == (kind != "H7")
