"""The gateways after the first one: they check who calls, make one attempt and never choose."""

import asyncio
from dataclasses import replace

import pytest
from hops import http, says
from network import EAST, HUB, KEYS, NOC, ROGUE, WEST, offer
from stage import APPLY, CARD, DIAG, LOOKUP, Stage, answered, done, error_of, failed, message, rpc

from abr.dataplane.errors import Code
from abr.names import Capability

FASTER = Capability.parse("netops.example/change.apply.srlinux")


@pytest.fixture
async def hub(certificates, tmp_path):
    """gw-hub, between gw-noc and the agents of east and west."""
    stage = Stage(certificates, tmp_path, HUB)
    yield stage
    await stage.transport.aclose()


@pytest.fixture
async def east(certificates, tmp_path):
    """gw-east with its agent, the last gateway on the way."""
    stage = Stage(certificates, tmp_path, EAST)
    stage.agent()
    yield stage
    await stage.transport.aclose()


async def test_a_transit_gateway_changes_nothing_but_via(hub):
    body = b'{"method":"SendMessage", "params": {"message": {"contextId": "c"}}, "id":7}'
    answer = b'{"id":7 ,"result":{"task":{"id":"t"}}}'
    passed = {
        "content-type": "application/json",
        "accept": "text/event-stream",
        "a2a-version": "1.0",
        "traceparent": "00-x-y-01",
    }
    ours = {
        "abrp-requested": str(FASTER),
        "abrp-origin": EAST,
        "abrp-start-by": str(int(hub.clock.time() * 1000) + 4711),
    }
    async with hub.hop(EAST, says(http(answer, abrp_served_by=EAST))) as east:
        via = {"abrp-via": "rogue.example, noc.example"}
        response = await hub.wan(f"gw.{NOC}", body, authorization="x", **via, **passed, **ours)
    assert response.content == answer
    assert response.headers["abrp-served-by"] == EAST
    [asked] = east.asked
    assert (asked.path, asked.body) == ("/fwd/netops.example/change.apply", body)
    for name in ("host", "content-length"):
        del asked.headers[name]
    via = {"abrp-via": "rogue.example, noc.example, hub.example"}
    assert asked.headers == passed | ours | via
    assert not hub.file.read_text()  # it remembers nothing


async def test_the_last_gateway_asks_its_agent(east):
    async with east.own_agent(says(done(by="liar.example"))) as agent:
        response = await east.neighbor(
            NOC, "SendMessage", message(), abrp_requested=str(FASTER), abrp_via="noc.example"
        )
    assert response.headers["abrp-served-by"] == EAST
    [asked] = agent.asked
    assert (asked.path, asked.json) == ("/", {"jsonrpc": "2.0", "id": 1} | asked.json)
    assert asked.headers["abrp-requested"] == str(FASTER)  # the agent may want to know
    assert asked.headers["abrp-via"] == "noc.example, east.example"


@pytest.mark.parametrize(
    "peer",
    [
        "noc-ops.noc.example",
        "agent.noc.example",
        "gw.stranger.example",
        "gw.hub.example",
        "xgw.noc.example",
        "gw",
        "",
        None,
    ],
)
async def test_only_the_gateways_of_neighbors_may_call(hub, peer):
    async with hub.hop(EAST, says(done())) as east:
        for via in (NOC, (peer or "").removeprefix("gw.")):
            headers = {"abrp_via": via, "abrp_origin": EAST, "abrp_requested": str(APPLY)}
            response = await hub.wan(peer, rpc("SendMessage", message()), **headers)
            assert error_of(response) == Code.NOT_PERMITTED
    assert east.asked == []


@pytest.mark.parametrize(
    "via",
    [None, "", ",", "east.example", "noc.example, east.example", "noc.example,", "NOC.example"],
)
async def test_the_caller_has_to_be_the_last_in_via(hub, via):
    async with hub.hop(EAST, says(done())) as east:
        response = await hub.neighbor(NOC, "SendMessage", message(), abrp_via=via, abrp_origin=EAST)
    assert error_of(response) == Code.NOT_PERMITTED
    assert east.asked == []


async def test_a_request_that_was_here_before(hub):
    around = f"{HUB}, {ROGUE}, {NOC}"
    async with hub.hop(EAST, says(done())) as east:
        response = await hub.neighbor(
            NOC, "SendMessage", message(), abrp_via=around, abrp_origin=EAST
        )
    assert error_of(response) == Code.LOOP_DETECTED
    assert east.asked == []


async def test_a_way_through_15_domains_and_not_through_16(hub):
    async with hub.hop(EAST, says(done())) as east:
        for count, code in ((14, None), (15, Code.LOOP_DETECTED)):
            via = ", ".join([*(f"d{n}.example" for n in range(count)), NOC])
            response = await hub.neighbor(
                NOC, "SendMessage", message(), abrp_via=via, abrp_origin=EAST
            )
            assert response.json().get("error", {}).get("code") == code
    assert len(east.asked) == 1


@pytest.mark.parametrize(
    ("header", "value", "code"),
    [
        ("abrp_requested", None, Code.INVALID_REQUEST),
        ("abrp_requested", "change.apply", Code.INVALID_REQUEST),
        ("abrp_requested", "netops.example/change", Code.NOT_PERMITTED),
        ("abrp_requested", "netops.example/change.applyx", Code.NOT_PERMITTED),
        ("abrp_requested", "secops.example/change.apply", Code.NOT_PERMITTED),
        ("abrp_origin", None, Code.INVALID_REQUEST),
        ("abrp_origin", "", Code.INVALID_REQUEST),
        ("abrp_origin", "east.example, west.example", Code.INVALID_REQUEST),
        ("abrp_origin", [EAST, WEST], Code.INVALID_REQUEST),
        ("abrp_start_by", "tomorrow", Code.INVALID_REQUEST),
    ],
)
async def test_headers_that_make_no_sense(hub, header, value, code):
    headers = {"abrp_origin": EAST} | {header: value}
    async with hub.hop(EAST, says(done())) as east:
        assert error_of(await hub.neighbor(NOC, "SendMessage", message(), **headers)) == code
    assert east.asked == []


async def test_after_the_start_limit_nothing_is_passed_on(hub, east):
    now = int(hub.clock.time() * 1000)
    for stage, target in ((hub, hub.hop(EAST, says(done()))), (east, east.own_agent(says(done())))):
        async with target as next_hop:
            for limit, late in ((now - 1, True), (now, False)):
                response = await stage.neighbor(
                    NOC, "SendMessage", message(), abrp_origin=EAST, abrp_start_by=str(limit)
                )
                assert (response.json().get("error", {}).get("code") == Code.TOO_LATE) is late
        assert len(next_hop.asked) == 1


async def test_only_the_very_name_in_the_url_counts(hub):
    """Else the gateways could follow different routes, and a request could go round in circles."""
    offer(hub.net[WEST], WEST, FASTER)
    hub.net.settle()
    async with (
        hub.hop(EAST, says(done())) as east,
        hub.hop(WEST, says(done(by=WEST))) as west,
    ):
        for name, origin, code in (
            (APPLY, EAST, None),
            (FASTER, WEST, None),
            (FASTER, EAST, Code.NO_ROUTE),
        ):
            response = await hub.neighbor(
                NOC, "SendMessage", message(), name, abrp_origin=origin, abrp_requested=str(FASTER)
            )
            assert response.json().get("error", {}).get("code") == code
    assert (len(east.asked), len(west.asked)) == (1, 1)


async def test_the_first_gateway_has_chosen_the_origin(hub):
    """gw-noc has noted who does the work. If gw-hub took another one, nobody would know where."""
    assert hub.core.best_exact(APPLY).via == EAST
    async with (
        hub.hop(EAST, says(done())) as east,
        hub.hop(WEST, says(done(by=WEST))) as west,
    ):
        response = await hub.neighbor(NOC, "SendMessage", message(), abrp_origin=WEST)
        assert response.headers["abrp-served-by"] == WEST
        hub.net[WEST].local_down(APPLY)
        hub.net.settle()
        response = await hub.neighbor(NOC, "SendMessage", message(), abrp_origin=WEST)
        assert error_of(response) == Code.NO_ROUTE
    assert (len(east.asked), len(west.asked)) == (0, 1)


async def test_a_neighbor_uses_only_what_it_may_know(certificates, tmp_path):
    """Our provider and our peer do not reach each other through us, whatever URL they guess."""
    noc = Stage(certificates, tmp_path, NOC)
    assert noc.core.best_exact(LOOKUP).via == HUB
    async with noc.hop(HUB, says(done(by=HUB))) as hub, noc.hop(EAST, says(done())) as east:
        for caller, name, origin in ((EAST, LOOKUP, HUB), (HUB, APPLY, EAST)):
            response = await noc.neighbor(
                caller, "SendMessage", message(), name, abrp_origin=origin
            )
            assert error_of(response) == Code.NO_ROUTE
            response = await noc.get(
                "wan",
                f"/fwd/{name}/.well-known/agent-card.json",
                f"gw.{caller}",
                abrp_via=caller,
                abrp_requested=str(name),
                abrp_origin=origin,
            )
            assert response.status_code == 404
    assert (hub.asked, east.asked) == ([], [])
    await noc.transport.aclose()


async def test_the_export_list_says_who_may_use_a_capability(hub, east):
    """An agent that nobody was told about cannot be called by those who guess its name."""
    for stage, target in (
        (hub, hub.hop(EAST, says(done()))),
        (east, east.own_agent(says(done()))),
    ):
        config = stage.core.config
        policy = replace(config.neighbors[NOC], exports=(str(DIAG),))
        closed = replace(config, neighbors=dict(config.neighbors) | {NOC: policy})
        async with target as next_hop:
            for settings, code in ((config, None), (closed, Code.NO_ROUTE)):
                stage.core.reconfigure(settings, KEYS)
                response = await stage.neighbor(NOC, "SendMessage", message(), abrp_origin=EAST)
                assert response.json().get("error", {}).get("code") == code
            stage.core.local_down(APPLY)  # a drained agent is not more open than others
            response = await stage.neighbor(NOC, "SendMessage", message(), abrp_origin=EAST)
            assert error_of(response) == Code.NO_ROUTE
        assert len(next_hop.asked) == 1


async def test_only_the_first_gateway_tries_again(hub):
    response = await hub.neighbor(NOC, "SendMessage", message(), abrp_origin=EAST)
    assert error_of(response) == Code.NEXT_HOP_UNREACHABLE
    [detail] = response.json()["error"]["data"]
    assert detail["metadata"] == {
        "capability": str(APPLY),
        "gateway": HUB,
        "tried": EAST,
    }
    assert len(hub.log.of("next_hop_failed")) == 1
    assert hub.core.best_exact(APPLY).via == WEST  # for the next request

    async def hangs_up(asked, writer):
        writer.close()

    async with hub.hop(WEST, hangs_up) as west:
        response = await hub.neighbor(NOC, "SendMessage", message(), DIAG, abrp_origin=WEST)
    assert error_of(response) == Code.OUTCOME_UNKNOWN  # though the capability is safe
    assert len(west.asked) == 1


async def test_the_error_of_the_next_gateway_goes_back_as_it_is(hub):
    answer = b'{"error": {"code": -31502, "message": "of gw-east", "data": [1]}, "id": 1}'
    async with hub.hop(EAST, says(http(answer))) as east:
        response = await hub.neighbor(NOC, "SendMessage", message(), abrp_origin=EAST)
    assert response.content == answer
    assert "abrp-served-by" not in response.headers
    assert len(east.asked) == 1


async def test_an_agent_that_refuses_the_connection(east):
    agent = east.agents[APPLY]
    response = await east.neighbor(NOC, "SendMessage", message())
    assert error_of(response) == Code.NEXT_HOP_UNREACHABLE
    assert len(agent.failures) == 1
    response = await east.neighbor(NOC, "SendMessage", message())
    assert error_of(response) == Code.NO_ROUTE


async def test_an_agent_that_is_drained_still_gets_what_is_meant_for_it(east):
    east.core.local_down(APPLY)
    async with east.own_agent(says(done(by=None))) as agent:
        response = await east.neighbor(NOC, "SendMessage", message())
        assert response.headers["abrp-served-by"] == EAST
        assert error_of(await east.neighbor(NOC, "SendMessage", message(), DIAG)) == Code.NO_ROUTE
        assert error_of(await east.client("SendMessage", message())) == Code.NO_ROUTE
        east.agents[APPLY].down()
        assert error_of(await east.neighbor(NOC, "SendMessage", message())) == Code.NO_ROUTE
    assert len(agent.asked) == 1


async def test_the_agent_dies_while_it_works(east):
    async def silent(asked, writer):
        east.wire.gone("agent.east.example")
        await asyncio.sleep(3600)

    async with east.own_agent(silent):
        response = await asyncio.wait_for(east.neighbor(NOC, "SendMessage", message()), 1)
    assert error_of(response) == Code.OUTCOME_UNKNOWN


async def test_the_limits_and_the_methods_are_the_same_on_this_side(east):
    room = 1024 * 1024 - len(rpc("SendMessage", message("")))
    async with east.own_agent(says(done(by=None))) as agent:
        for more, status in ((0, 200), (1, 413)):
            response = await east.neighbor(NOC, "SendMessage", message("x" * (room + more)))
            assert response.status_code == status
        for method, code in (
            ("CreateTaskPushNotificationConfig", Code.PUSH_NOTIFICATION_NOT_SUPPORTED),
            ("GetExtendedAgentCard", Code.UNSUPPORTED_OPERATION),
            ("Foo", Code.METHOD_NOT_FOUND),
        ):
            assert error_of(await east.neighbor(NOC, method, {})) == code
    assert len(agent.asked) == 1


# What the origin remembers


async def test_a_task_belongs_to_the_domain_that_asked_first(east):
    """The way may change, noc.example stays its owner. Nobody else can see that it exists."""
    async with east.own_agent(says(done("t-1", by=None))) as agent:
        await east.neighbor(NOC, "SendMessage", message())
        through_hub = {"abrp_via": "noc.example, hub.example"}
        assert (
            "result" in (await east.neighbor(HUB, "GetTask", {"id": "t-1"}, **through_hub)).json()
        )
        for method in ("GetTask", "CancelTask", "SubscribeToTask"):
            for task in ("t-1", "t-2"):
                response = await east.neighbor(HUB, method, {"id": task})
                assert error_of(response) == Code.TASK_NOT_FOUND
        response = await east.neighbor(HUB, "SendMessage", message(taskId="t-1"))
        assert error_of(response) == Code.TASK_NOT_FOUND
        response = await east.neighbor(HUB, "SendMessage", message(contextId="c-1"))
        assert error_of(response) == Code.TASK_NOT_FOUND
    assert len(agent.asked) == 2


async def test_the_origin_writes_a_context_down_before_the_agent_gets_it(east):
    seen = []

    async def looks(asked, writer):
        seen.append(east.owners.find("context", "mine", f"wan/{NOC}", APPLY))
        writer.write(failed(-32603, by=None))

    async with east.own_agent(looks):
        await east.neighbor(NOC, "SendMessage", message(contextId="mine"))
    assert seen[0].origin == EAST
    assert east.owners.find("context", "mine", f"wan/{NOC}", APPLY)  # the agent has answered


async def test_the_origin_forgets_what_was_certainly_not_done(east):
    response = await east.neighbor(NOC, "SendMessage", message(contextId="mine"))
    assert error_of(response) == Code.NEXT_HOP_UNREACHABLE
    assert not east.owners.find("context", "mine", f"wan/{NOC}", APPLY)


async def test_the_origin_does_not_forget_what_may_have_been_done(east):
    async def hangs_up(asked, writer):
        writer.close()

    async with east.own_agent(hangs_up):
        response = await east.neighbor(NOC, "SendMessage", message(contextId="mine"))
    assert error_of(response) == Code.OUTCOME_UNKNOWN
    assert east.owners.find("context", "mine", f"wan/{NOC}", APPLY)


async def test_a_domain_lists_only_its_own_tasks(east):
    async with east.own_agent(says(done("t-1", "c-1", by=None), done("t-2", "c-2", by=None))):
        await east.neighbor(NOC, "SendMessage", message())
        await east.neighbor(HUB, "SendMessage", message())
    both = {"tasks": [{"id": "t-1"}, {"id": "t-2"}, {"id": "t-3"}], "totalSize": 3}
    async with east.own_agent(says(answered(both, by=None))):
        response = await east.neighbor(NOC, "ListTasks", {})
    assert response.json()["result"] == {"tasks": [{"id": "t-1"}], "totalSize": 1}


async def test_the_card_goes_on_octet_by_octet(hub, east):
    path = f"/fwd/{APPLY}/.well-known/agent-card.json"
    headers = {"abrp_requested": str(APPLY), "abrp_origin": EAST}
    own = await east.get("wan", path, "gw.hub.example", abrp_via=HUB, **headers)
    assert (own.status_code, own.content) == (200, CARD)
    odd = b'{ "name" : "\xc3\xa9", "signatures": [1] }\n'
    async with hub.hop(EAST, says(http(odd))) as gateway:
        response = await hub.get("wan", path, "gw.noc.example", abrp_via=NOC, **headers)
    assert (response.status_code, response.content) == (200, odd)
    [asked] = gateway.asked
    assert (asked.method, asked.path) == ("GET", path)
    assert asked.headers["abrp-via"] == "noc.example, hub.example"
