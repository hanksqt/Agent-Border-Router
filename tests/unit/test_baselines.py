"""Doing it without ABRP, for comparison (Section 4.16): what the baselines do and do not get."""

from functools import partial

import pytest
from hops import http, says
from network import EAST, HUB, KEYS, LAB, NOC, WEST, Network, offer
from stage import APPLY, DIAG, Stage, done, error_of, failed, message, on

from abr.config import Lab
from abr.dataplane import forward
from abr.dataplane.cards import PATH
from abr.dataplane.errors import Code
from abr.lab import baselines
from abr.names import Capability

FIXED = {"next_hop_source": "static", "providers": [EAST]}
DIRECTORY = {"next_hop_source": "directory", "providers": [EAST, WEST]}


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setenv("ABR_LAB", "1")
    monkeypatch.setattr(forward, "WAITS", (0.001, 0.001, 0.001))


class Arena(Network):
    """The lab, and every gateway has the switches. Without `connect` there is no session at all."""

    def __init__(self):
        super().__init__(LAB)
        self.lab = {}
        for domain, normal in list(self.cores.items()):
            self.lab[domain] = Lab()
            core = baselines.Core(
                partial(self.lab.get, domain), normal.config, KEYS, self.clock, normal.log
            )
            core.clock, core.log = self.clock, normal.log
            self.cores[domain] = core

    def switch(self, domain, **switches):
        """As the gateway does it after POST /lab."""
        self.lab[domain] = Lab(**switches)
        self[domain].reconfigure(self[domain].config, KEYS)


@pytest.fixture
async def at(certificates, tmp_path):
    """Makes the stage for one gateway."""
    stages = []

    def make(domain, **switches):
        arena = Arena()
        arena.switch(domain, **switches)
        stages.append(Stage(certificates, tmp_path, domain, arena, baselines.Forwarder))
        return stages[-1]

    yield make
    for stage in stages:
        await stage.transport.aclose()


async def hangs_up(asked, writer):
    writer.close()


def route(stage, *domains):
    """The sessions are up, and these domains offer APPLY."""
    stage.net.connect()
    for domain in domains:
        offer(stage.net[domain], domain, APPLY)
    stage.net.settle()


# Where a request goes


@pytest.mark.parametrize("switches", [FIXED, DIRECTORY])
async def test_a_partner_is_enough_and_no_session_is_needed(at, switches):
    noc = at(NOC, **switches)
    async with noc.hop(EAST, says(done())) as east:
        response = await noc.client("SendMessage", message())
    assert response.json()["result"]["task"]["id"] == "t-1"
    [asked] = east.asked
    assert asked.path == f"/fwd/{APPLY}"
    assert (asked.headers["abrp-via"], asked.headers["abrp-origin"]) == (NOC, EAST)


async def test_a_fixed_partner_gets_four_chances_and_nobody_else_gets_one(at):
    """ABRP knows that east is gone and that west would do it, and this must not help."""
    noc = at(NOC, **FIXED)
    route(noc, WEST)
    async with on(
        east := noc.hop(EAST, says(failed(Code.NO_ROUTE))), hub := noc.hop(HUB, says(done()))
    ):
        response = await noc.client("SendMessage", message())
    assert error_of(response) == Code.NO_ROUTE
    assert (len(east.asked), hub.asked) == (4, [])


async def test_a_change_that_a_partner_may_have_begun_is_not_sent_again(at):
    """The rule of Section 3.20 does not depend on where the next hop comes from."""
    noc = at(NOC, **FIXED)
    async with noc.hop(EAST, hangs_up) as east:
        response = await noc.client("SendMessage", message())
    assert (error_of(response), len(east.asked)) == (Code.OUTCOME_UNKNOWN, 1)


async def test_a_directory_entry_is_kept_until_its_time_is_over(at):
    noc = at(NOC, **DIRECTORY)
    async with on(east := noc.hop(EAST, says(done())), hub := noc.hop(HUB, says(done(by=WEST)))):
        await noc.client("SendMessage", message())
        noc.clock.advance(10)
        noc.net.switch(NOC, **DIRECTORY | {"providers": [WEST]})
        noc.clock.advance(19.9)
        await noc.client("SendMessage", message())
        assert (len(east.asked), hub.asked) == (2, [])
        noc.clock.advance(0.1)  # 30 s after the first request, not after the change
        await noc.client("SendMessage", message())
    assert len(east.asked) == 2
    [asked] = hub.asked  # west is no neighbor of noc
    assert (asked.path, asked.headers["abrp-origin"]) == (f"/fwd/{APPLY}", WEST)


async def test_its_time_can_be_shorter(at):
    noc = at(NOC, **DIRECTORY, directory_ttl=6)
    async with on(east := noc.hop(EAST, says(done())), hub := noc.hop(HUB, says(done(by=WEST)))):
        await noc.client("SendMessage", message())
        noc.net.switch(NOC, **DIRECTORY | {"providers": [WEST], "directory_ttl": 6})
        noc.clock.advance(6)
        await noc.client("SendMessage", message())
    assert (len(east.asked), len(hub.asked)) == (1, 1)


async def test_the_next_experiment_begins_with_an_empty_cache(at):
    noc = at(NOC, **DIRECTORY | {"providers": [WEST]})
    async with on(east := noc.hop(EAST, says(done())), hub := noc.hop(HUB, says(done(by=WEST)))):
        await noc.client("SendMessage", message())
        noc.net.switch(NOC)
        noc.net.switch(NOC, **DIRECTORY)
        await noc.client("SendMessage", message())
    assert (len(east.asked), len(hub.asked)) == (1, 1)


@pytest.mark.parametrize("origin", [EAST, WEST])
async def test_a_transit_passes_it_on_to_whom_the_first_gateway_has_chosen(at, origin):
    hub = at(HUB, **FIXED)
    async with hub.hop(origin, says(done(by=origin))) as chosen:
        response = await hub.neighbor(NOC, "SendMessage", message(), abrp_origin=origin)
    assert response.headers["abrp-served-by"] == origin
    [asked] = chosen.asked
    assert asked.headers["abrp-via"] == f"{NOC}, {HUB}"


async def test_the_gateway_of_a_dead_partner_does_not_help(at):
    """It knows a route to west, and it is not asked for that."""
    east = at(EAST, **FIXED)
    route(east, WEST)
    agent = east.agent()
    async with on(own := east.own_agent(says(done())), hub := east.hop(HUB, says(done(by=WEST)))):
        response = await east.neighbor(NOC, "SendMessage", message())
        assert response.headers["abrp-served-by"] == EAST
        agent.down()
        response = await east.neighbor(NOC, "SendMessage", message())
    assert error_of(response) == Code.NO_ROUTE
    assert (len(own.asked), hub.asked) == (1, [])


async def test_nobody_leads_to_a_domain_without_a_provider(at):
    """hub has no provider that it could turn to."""
    hub = at(HUB, next_hop_source="static", providers=["nowhere.example"])
    assert error_of(await hub.client("SendMessage", message())) == Code.NO_ROUTE
    response = await hub.get("lan", f"/cap/{APPLY}{PATH}", f"client.{HUB}")
    assert (response.status_code, response.json()["error"]) == (404, "NO_ROUTE")


async def test_the_card_is_not_checked_because_nobody_signed_its_digest(at):
    noc = at(NOC, **FIXED)
    card = b'{"name": "agent-east", "supportedInterfaces": []}'
    async with noc.hop(EAST, says(http(card))) as east:
        response = await noc.get("lan", f"/cap/{APPLY}{PATH}", f"noc-ops.{NOC}")
    assert response.status_code == 200
    assert response.json()["supportedInterfaces"][0]["url"].endswith(f"/cap/{APPLY}")
    assert [asked.path for asked in east.asked] == [f"/fwd/{APPLY}{PATH}"]


async def test_with_abrp_it_is_checked_as_always(at):
    noc = at(NOC)
    route(noc, EAST)
    async with noc.hop(EAST, says(http(b'{"name": "agent-east"}'))):
        response = await noc.get("lan", f"/cap/{APPLY}{PATH}", f"noc-ops.{NOC}")
    assert response.json()["error"] == "CARD_DIGEST_MISMATCH"


# Without one of the rules


@pytest.mark.parametrize("naive", [True, False])
async def test_a_naive_gateway_sends_a_change_twice(at, naive):
    noc = at(NOC, naive_retry=naive)
    route(noc, EAST, WEST)

    async def dies(asked, writer):
        """The gateway of east is gone after it has got the request."""
        noc.net.cut(NOC, EAST)
        noc.net.settle()
        writer.close()

    async with on(east := noc.hop(EAST, dies), hub := noc.hop(HUB, says(done(by=WEST)))):
        response = await noc.client("SendMessage", message())
    assert len(east.asked) == 1
    if naive:
        assert response.headers["abrp-served-by"] in (EAST, WEST)
        assert [asked.json for asked in hub.asked] == [asked.json for asked in east.asked]
    else:
        assert (error_of(response), hub.asked) == (Code.OUTCOME_UNKNOWN, [])


@pytest.mark.parametrize("wish", [None, "1800000001000"])
async def test_a_request_without_a_start_limit(at, wish):
    headers = {"abrp_start_by": wish} if wish else {}
    noc = at(NOC, no_start_limit=True)
    route(noc, EAST)
    async with noc.hop(EAST, says(done())) as east:
        await noc.client("SendMessage", message(), **headers)
        noc.net.switch(NOC)
        await noc.client("SendMessage", message(), **headers)
    without, normal = (asked.headers.get("abrp-start-by") for asked in east.asked)
    assert (without, normal) == (None, wish or "1800000010000")


# More names than there are


def more(arena, domain, number, *, up=True):
    """As the gateway does it after POST /lab: it announces everything of its own again."""
    core = arena[domain]
    routes = {name: route for name, route in core._local.items() if ".x" not in str(name)}
    arena.switch(domain, extra=number)
    for name, own in routes.items():
        if up:
            core.local_up(name, own.grant, own.origin.safe, own.origin.card_digest)
        else:
            core.local_down(name)
    arena.settle()


def names(arena, domain=NOC):
    return [str(name) for name, _ in arena[domain].catalog()]


def test_extra_names_travel_like_all_others():
    arena = Arena()
    arena.connect()
    for domain in (EAST, WEST):
        offer(arena[domain], domain, APPLY, max_extra=1)
    offer(arena[WEST], WEST, DIAG, safe=True)  # its grant allows no longer name
    arena.settle()
    before = names(arena)
    assert before == [str(APPLY), str(DIAG)]
    more(arena, EAST, 3)
    more(arena, WEST, 3)
    assert names(arena) == [str(APPLY), *(f"{APPLY}.x{n}" for n in range(3)), str(DIAG)]
    new = Capability.parse(f"{APPLY}.x2")
    assert arena[NOC].best_exact(new).path == [EAST]
    assert [core.log.of("route_refused") for core in arena.cores.values()] == [[]] * 5
    more(arena, EAST, 2)
    assert arena[NOC].best_exact(new).path == [WEST, HUB]
    more(arena, WEST, 0)
    more(arena, EAST, 0)
    assert names(arena) == before


def test_they_go_when_the_agent_goes():
    arena = Arena()
    arena.connect()
    offer(arena[EAST], EAST, APPLY, max_extra=1)
    offer(arena[EAST], EAST, Capability.parse(f"{APPLY}.srlinux"))
    more(arena, EAST, 2)
    assert len(names(arena)) == 4
    arena[EAST].local_down(APPLY)
    arena.settle()
    assert names(arena) == [f"{APPLY}.srlinux"]  # this one was offered for itself


def test_they_are_refreshed():
    arena = Arena()
    arena.connect()
    offer(arena[EAST], EAST, APPLY, max_extra=1)
    more(arena, EAST, 2)
    arena.tick(100)
    assert len(names(arena)) == 3
