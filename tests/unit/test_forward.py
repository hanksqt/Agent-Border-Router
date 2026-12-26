"""The first gateway: it chooses who does the work, and it is the only one that tries again."""

import asyncio
import time

import pytest
from hops import http, place, says
from network import EAST, HUB, NOC, WEST
from stage import APPLY, DIAG, LOOKUP, Stage, answered, done, error_of, failed, message, on, rpc

from abr.dataplane import forward
from abr.dataplane.errors import Code
from abr.names import Capability

FASTER = Capability.parse("netops.example/change.apply.srlinux")


@pytest.fixture
async def stage(certificates, tmp_path, monkeypatch):
    monkeypatch.setattr(forward, "WAITS", (0.001, 0.001, 0.001))
    stage = Stage(certificates, tmp_path)
    yield stage
    await stage.transport.aclose()


async def hangs_up(asked, writer):
    writer.close()


def in_turn(*answers):
    """One behavior per request, the last one for all that follow."""
    left = list(answers)

    async def answer(asked, writer):
        await (left.pop(0) if len(left) > 1 else left[0])(asked, writer)

    return answer


# What is passed on


async def test_the_body_goes_on_octet_by_octet_and_so_does_the_answer(stage):
    params = b'{"message":{"parts":[{"text":"\\u00e9 \xc3\xa9"}]}}'
    body = b'{ "method":"SendMessage","params":' + params + b',"id":"a" }'
    answer = b'{"id":"a",  "result":{"message":{"messageId":"m"}}, "x":1.0}'
    async with stage.hop(EAST, says(http(answer, abrp_served_by=EAST))) as east:
        response = await stage.lan("noc-ops.noc.example", body)
    assert response.content == answer
    assert response.headers["content-type"] == "application/json"
    assert response.headers["abrp-served-by"] == EAST
    assert east.asked[0].body == body


async def test_the_announced_name_is_in_the_url_and_the_wanted_one_in_a_header(stage):
    async with stage.hop(EAST, says(done())) as east:
        await stage.client("SendMessage", message(), FASTER)
    [asked] = east.asked
    assert (asked.method, asked.path) == ("POST", "/fwd/netops.example/change.apply")
    assert asked.headers["abrp-requested"] == str(FASTER)
    assert asked.headers["abrp-origin"] == EAST
    assert asked.headers["abrp-via"] == NOC


async def test_only_these_headers_leave_the_domain(stage):
    passed = {
        "content_type": "application/json; charset=utf-8",
        "accept": "application/json, text/event-stream",
        "a2a_version": "1.0",
        "a2a_extensions": "https://x.example/ext",
        "traceparent": "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01",
    }
    kept = {
        "authorization": "Bearer secret",
        "cookie": "session=secret",
        "x_api_key": "secret",
        "abrp_via": "hub.example",
        "abrp_origin": "west.example",
        "abrp_requested": "secops.example/host.isolate",
        "abrp_served_by": "west.example",
        "abrp_anything": "x",
    }
    async with stage.hop(EAST, says(done())) as east:
        await stage.client("SendMessage", message(), **passed, **kept)
    headers = east.asked[0].headers
    for name in ("host", "content-length"):
        del headers[name]
    assert headers == {name.replace("_", "-"): value for name, value in passed.items()} | {
        "abrp-via": NOC,
        "abrp-requested": str(APPLY),
        "abrp-origin": EAST,
        "abrp-start-by": str(int(stage.clock.time() * 1000) + 10_000),
    }


@pytest.mark.parametrize(("wish", "limit"), [(3_000, 3_000), (99_000, 10_000)])
async def test_a_client_can_only_shorten_the_start_limit(stage, wish, limit):
    now = int(stage.clock.time() * 1000)
    async with stage.hop(EAST, says(done())) as east:
        await stage.client("SendMessage", message(), abrp_start_by=str(now + wish))
    assert east.asked[0].headers["abrp-start-by"] == str(now + limit)


@pytest.mark.parametrize("value", ["", "soon", "-1", "1e3", "1_000", "9" * 20, "1, 2", ["1", "2"]])
async def test_a_start_limit_that_is_no_number_is_refused(stage, value):
    async with stage.hop(EAST, says(done())) as east:
        response = await stage.client("SendMessage", message(), abrp_start_by=value)
    assert error_of(response) == Code.INVALID_REQUEST
    assert east.asked == []


async def test_a_body_of_one_mib_and_one_octet_more(stage):
    room = 1024 * 1024 - len(rpc("SendMessage", message("")))
    async with stage.hop(EAST, says(done())) as east:
        assert (await stage.client("SendMessage", message("x" * room))).status_code == 200
        assert (await stage.client("SendMessage", message("x" * (room + 1)))).status_code == 413
    assert [len(asked.body) for asked in east.asked] == [1024 * 1024]


@pytest.mark.parametrize(
    ("method", "params"),
    [
        ("SendMessage", message()),
        ("SendStreamingMessage", message()),
        ("ListTasks", {}),
    ],
)
async def test_methods_that_need_no_task(stage, method, params):
    async with stage.hop(EAST, says(answered({"tasks": []}))) as east:
        assert "result" in (await stage.client(method, params)).json()
    assert east.asked[0].json["method"] == method


@pytest.mark.parametrize(
    ("body", "code"),
    [
        (rpc("CreateTaskPushNotificationConfig", {}), Code.PUSH_NOTIFICATION_NOT_SUPPORTED),
        (rpc("GetExtendedAgentCard", {}), Code.UNSUPPORTED_OPERATION),
        (rpc("Foo", {}), Code.METHOD_NOT_FOUND),
        (rpc("GetTask", {}), Code.INVALID_PARAMS),
        (b"{", Code.PARSE_ERROR),
        (b"[]", Code.INVALID_REQUEST),
    ],
)
async def test_what_is_answered_right_here(stage, body, code):
    async with stage.hop(EAST, says(done())) as east:
        response = await stage.lan("noc-ops.noc.example", body)
    assert error_of(response) == code
    assert response.json()["id"] == (1 if b"id" in body else None)
    assert east.asked == []


@pytest.mark.parametrize("id", ["1e999", "NaN", "1.5", "[1]", "{}"])
async def test_an_id_that_no_answer_could_repeat(stage, id):
    async with stage.hop(EAST, says(done())) as east:
        body = rpc("SendMessage", message()).replace(b'"id": 1', b'"id": ' + id.encode())
        response = await stage.lan("noc-ops.noc.example", body)
    assert error_of(response) == Code.INVALID_REQUEST
    assert response.json()["id"] is None
    assert east.asked == []


async def test_half_a_character_in_what_an_error_repeats(stage):
    response = await stage.lan("noc-ops.noc.example", rpc("\ud83d", {}, id="\ud83d"))
    assert error_of(response) == Code.METHOD_NOT_FOUND
    assert response.json()["id"] == "\ud83d"
    assert response.headers["content-type"] == "application/json"


@pytest.mark.parametrize(
    "peer",
    [
        "gw.east.example",
        "noc-ops.east.example",
        "a.noc-ops.noc.example",
        "noc.example",
        ".noc.example",
        "noc-opsXnoc.example",
        None,  # a certificate with no name, or with two
    ],
)
async def test_the_lan_side_is_only_for_our_own_clients(stage, peer):
    async with stage.hop(EAST, says(done())) as east:
        response = await stage.lan(peer, rpc("SendMessage", message()))
    assert error_of(response) == Code.NOT_PERMITTED
    assert response.json()["id"] == 1
    assert east.asked == []


@pytest.mark.parametrize("name", ["netops.example", "netops.example/", "NETOPS.example/x", "a/b"])
async def test_a_url_without_a_capability(stage, name):
    assert error_of(await stage.client("SendMessage", message(), name)) == Code.NO_ROUTE


async def test_a_slash_at_the_end_of_the_url_does_not_matter(stage):
    """An HTTP client that joins the URL of the card with a path of its own adds one."""
    async with stage.hop(EAST, says(done())) as east:
        response = await stage.client("SendMessage", message(), f"{FASTER}/")
    assert "result" in response.json()
    assert east.asked[0].headers["abrp-requested"] == str(FASTER)


# The table of Section 3.20, row by row


async def test_no_route_and_then_there_is_one(stage):
    """gw-noc looks again, and in the meantime an agent has come up."""
    stage.net.cut(NOC, EAST)
    stage.net.cut(HUB, NOC)
    forward.WAITS = (0.001, 0.05, 0.001)
    async with stage.hop(EAST, says(done())) as east:
        waiting = asyncio.create_task(stage.client("SendMessage", message()))
        await asyncio.sleep(0.02)
        stage.net.connect((EAST, NOC))
        stage.net.settle()
        assert "result" in (await waiting).json()
    assert len(east.asked) == 1


def test_the_values_of_section_3_12(monkeypatch):
    monkeypatch.undo()
    assert forward.START_LIMIT == 10
    assert forward.WAITS == (0.05, 0.1, 0.2)
    assert forward.CARD_WAITS == (0.1, 0.1, 0.1)
    assert forward.BLOCK == 5


async def test_no_route_at_all(stage, monkeypatch):
    monkeypatch.undo()  # the real waits of 50, 100 and 200 ms
    missing = Capability.parse("netops.example/nothing")
    started = time.monotonic()
    response = await stage.client("SendMessage", message(), missing)
    assert 0.35 <= time.monotonic() - started < 0.8
    assert error_of(response) == Code.NO_ROUTE
    [detail] = response.json()["error"]["data"]
    assert detail["metadata"] == {"capability": str(missing), "gateway": NOC, "tried": ""}
    [event] = stage.log.of("request_failed")
    assert event == {
        "ev": "request_failed",
        "reason": "NO_ROUTE",
        "capability": str(missing),
        "via": None,
    }


async def test_a_refused_connection_leads_to_the_next_best_route_at_once(stage):
    forward.WAITS = (5, 5, 5)
    async with stage.hop(HUB, says(done())) as hub:
        response = await asyncio.wait_for(stage.client("SendMessage", message()), 1)
    assert "result" in response.json()
    assert hub.asked[0].headers["abrp-origin"] == EAST  # the same agent, over the other path
    [event] = stage.log.of("next_hop_failed")
    assert event["to"] == "gw.east.example"
    for passed, via in ((4.9, HUB), (0.1, EAST)):  # blocked for 5 s, and for everybody
        stage.clock.advance(passed)
        stage.core.tick()
        assert stage.core.best_exact(APPLY).via == via


async def test_every_connection_is_refused(stage):
    response = await stage.client("SendMessage", message())
    assert error_of(response) == Code.NEXT_HOP_UNREACHABLE
    [detail] = response.json()["error"]["data"]
    assert detail["metadata"]["tried"] == "east.example, hub.example"


@pytest.mark.parametrize("code", [Code.NO_ROUTE, Code.NEXT_HOP_UNREACHABLE, Code.LOOP_DETECTED])
async def test_an_error_of_the_next_gateway_is_tried_again(stage, code):
    async with stage.hop(EAST, says(failed(code), failed(code), done())) as east:
        assert "result" in (await stage.client("SendMessage", message())).json()
    assert len(east.asked) == 3


@pytest.mark.parametrize("code", [Code.NO_ROUTE, Code.NEXT_HOP_UNREACHABLE, Code.LOOP_DETECTED])
async def test_and_is_the_answer_in_the_end(stage, code):
    async with stage.hop(EAST, says(failed(code))) as east:
        assert error_of(await stage.client("SendMessage", message())) == code
    assert len(east.asked) == 4


async def test_the_waits_between_these_attempts(stage, monkeypatch):
    """The news about a better way needs a moment."""
    monkeypatch.undo()
    async with stage.hop(EAST, says(failed(Code.NO_ROUTE))):
        started = time.monotonic()
        await stage.client("SendMessage", message())
    assert 0.35 <= time.monotonic() - started < 0.8


async def test_the_way_changes_between_two_attempts(stage):
    """The agent of east dies. The request waits 50 ms and goes to west (Section 4.2)."""

    async def dies(asked, writer):
        writer.write(failed(Code.NO_ROUTE))
        stage.net[EAST].local_down(APPLY)
        stage.net.settle()

    async with (
        stage.hop(EAST, dies),
        stage.hop(HUB, says(done(by=WEST))) as hub,
    ):
        response = await stage.client("SendMessage", message())
    assert response.headers["abrp-served-by"] == WEST
    assert hub.asked[0].headers["abrp-origin"] == WEST


UNKNOWN = {
    "the connection broke": hangs_up,
    "the next gateway does not know": says(failed(Code.OUTCOME_UNKNOWN)),
    "HTTP 500": says(http(b"Internal Server Error", 500, content_type="text/plain")),
    "an answer that is none": says(http(b'{"jsonrpc": "2.0", "id": 1}')),
}


async def test_a_result_next_to_an_error_that_is_null(stage):
    """From a gateway that does not say who answered."""
    answer = b'{"jsonrpc": "2.0", "id": 1, "result": {}, "error": null}'
    async with stage.hop(EAST, says(http(answer))):
        assert (await stage.client("SendMessage", message())).content == answer


@pytest.mark.parametrize("unknown", UNKNOWN.values(), ids=UNKNOWN)
async def test_an_unknown_outcome_ends_a_change(stage, unknown):
    async with stage.hop(EAST, unknown) as east, stage.hop(HUB, says(done())) as hub:
        assert error_of(await stage.client("SendMessage", message())) == Code.OUTCOME_UNKNOWN
    assert (len(east.asked), len(hub.asked)) == (1, 0)
    assert stage.log.of("asked_again") == []


@pytest.mark.parametrize("unknown", UNKNOWN.values(), ids=UNKNOWN)
async def test_an_unknown_outcome_of_a_safe_capability_is_tried_again(stage, unknown):
    async with stage.hop(HUB, in_turn(unknown, unknown, says(done(by=HUB)), unknown)) as hub:
        assert "result" in (await stage.client("SendMessage", message(), DIAG)).json()
        assert len(hub.asked) == 3
        response = await stage.client("SendMessage", message(), DIAG)
    assert error_of(response) == Code.OUTCOME_UNKNOWN
    assert len(hub.asked) == 7
    again = {"ev": "asked_again", "capability": DIAG, "first": HUB, "then": HUB}
    assert stage.log.of("asked_again") == [again] * 5


async def test_the_error_says_where_the_request_was_lost(stage):
    """Nearest to the agent is best: the next gateway knows more than we do."""
    async with stage.hop(EAST, says(failed(Code.OUTCOME_UNKNOWN))):
        response = await stage.client("SendMessage", message())
    assert response.json()["error"]["data"] == ["of the next gateway"]
    async with stage.hop(HUB, hangs_up):
        response = await stage.client("SendMessage", message(), DIAG)
    [detail] = response.json()["error"]["data"]
    assert detail["metadata"] == {"capability": str(DIAG), "gateway": NOC, "tried": HUB}


async def test_the_target_is_declared_down_during_the_handshake(stage):
    """Certainly not done, so the next best way is right. And the neighbor is not blocked."""

    async def accepts(reader, writer):
        stage.net.cut(EAST, NOC)
        stage.wire.gone("gw.east.example")
        await reader.read()
        writer.close()

    server = await asyncio.start_server(accepts, *place("gw.east.example"))
    async with server, stage.hop(HUB, says(done())) as hub:
        assert "result" in (await stage.client("SendMessage", message())).json()
    assert len(hub.asked) == 1
    stage.net.connect((EAST, NOC))
    stage.net.settle()
    assert stage.core.best_exact(APPLY).via == EAST


async def test_the_target_is_declared_down_while_a_request_waits(stage):
    async def silent(asked, writer):
        stage.wire.gone("gw.east.example")
        await asyncio.sleep(3600)

    async with stage.hop(EAST, silent):
        response = await asyncio.wait_for(stage.client("SendMessage", message()), 1)
    assert error_of(response) == Code.OUTCOME_UNKNOWN
    assert stage.core.best_exact(APPLY).via == EAST  # no connection failed, so nobody is blocked


async def test_the_start_limit_passes_while_the_gateway_looks_for_a_way(stage):
    async def slow(asked, writer):
        stage.clock.advance(10.001)
        writer.write(failed(Code.NO_ROUTE))

    async with stage.hop(EAST, slow) as east:
        assert error_of(await stage.client("SendMessage", message())) == Code.TOO_LATE
    assert len(east.asked) == 1


@pytest.mark.parametrize("code", [Code.NO_ROUTE, Code.OUTCOME_UNKNOWN, -32002, -32601, -1])
async def test_an_answer_of_the_agent_is_final_whatever_it_says(stage, code):
    """It has done something, so nobody may try again."""
    async with stage.hop(EAST, says(failed(code, by=EAST))) as east:
        assert error_of(await stage.client("SendMessage", message())) == code
    assert len(east.asked) == 1


# What the table leaves open


@pytest.mark.parametrize("last", [failed(Code.NO_ROUTE), failed(Code.TASK_NOT_FOUND)])
async def test_an_unknown_outcome_stays_unknown(stage, last):
    """The second attempt failed for certain. That says nothing about the first."""
    async with stage.hop(HUB, in_turn(hangs_up, says(last))) as hub:
        response = await stage.client("SendMessage", message(), DIAG)
    assert error_of(response) == Code.OUTCOME_UNKNOWN
    assert len(hub.asked) > 1


async def test_and_so_it_does_when_the_time_runs_out(stage):
    async def too_long(asked, writer):
        stage.clock.advance(11)
        writer.close()

    async with stage.hop(HUB, too_long) as hub:
        response = await stage.client("SendMessage", message(), DIAG)
    assert error_of(response) == Code.OUTCOME_UNKNOWN
    assert len(hub.asked) == 1


@pytest.mark.parametrize("code", [Code.NOT_PERMITTED, Code.TOO_LATE, Code.INTERNAL_ERROR, -32099])
async def test_other_errors_of_the_next_gateway_are_passed_on(stage, code):
    async with stage.hop(EAST, says(failed(code))) as east:
        assert error_of(await stage.client("SendMessage", message())) == code
    assert len(east.asked) == 1


async def test_a_capability_of_our_own_agent(certificates, tmp_path, monkeypatch):
    """gw-hub is the first gateway for its own clients, and its own agent is the best way."""
    stage = Stage(certificates, tmp_path, HUB)
    agent = stage.agent(LOOKUP, safe=True)
    response = await stage.client("SendMessage", message(), LOOKUP)
    assert error_of(response) == Code.NEXT_HOP_UNREACHABLE
    assert len(agent.failures) == 1
    stage.agent(LOOKUP, safe=True)
    async with stage.own_agent(says(done(by=None))) as own:
        response = await stage.client("SendMessage", message(), LOOKUP)
    assert response.headers["abrp-served-by"] == HUB
    assert (own.asked[0].path, own.asked[0].headers["abrp-via"]) == ("/", HUB)
    await stage.transport.aclose()


async def test_a_capability_of_our_own_agent_that_another_domain_has_too(certificates, tmp_path):
    """The agent of hub dies during a request that can be repeated. West has one too."""
    stage = Stage(certificates, tmp_path, HUB)
    agent = stage.agent(DIAG, safe=True)

    async def dies(asked, writer):
        agent.down()
        stage.wire.gone(agent.host)
        await asyncio.sleep(3600)

    async with on(stage.own_agent(dies), stage.hop(WEST, says(done(by=WEST)))):
        response = await stage.client("SendMessage", message(), DIAG)
    assert response.headers["abrp-served-by"] == WEST
    [event] = stage.log.of("asked_again")
    assert (event["first"], event["then"]) == (HUB, WEST)
    await stage.transport.aclose()


async def test_a_change_at_our_own_agent_is_never_repeated(certificates, tmp_path):
    """Whether it is announced or drained."""
    stage = Stage(certificates, tmp_path, EAST)
    stage.agent()
    stage.owners.remember("task", "t-1", "lan/someone", EAST, APPLY)
    async with stage.own_agent(hangs_up) as own:
        for asked in (1, 2):
            response = await stage.client("GetTask", {"id": "t-1"}, who="someone")
            assert error_of(response) == Code.OUTCOME_UNKNOWN
            assert len(own.asked) == asked
            stage.core.local_down(APPLY)
    await stage.transport.aclose()


async def test_a_long_name_fills_neither_the_log_nor_the_answer(stage):
    response = await stage.client("SendMessage", message(), "x" * 60_000)
    assert len(stage.log.of("request_failed")[0]["capability"]) == 255
    assert len(response.content) < 1000


async def test_the_catalog_lists_what_can_be_reached_now(stage):
    response = await stage.get("lan", "/catalog", "noc-ops.noc.example")
    assert response.json() == {
        "capabilities": [
            {"name": str(APPLY), "safe": False},
            {"name": str(DIAG), "safe": True},
            {"name": str(LOOKUP), "safe": True},
        ]
    }
    stage.net.cut(HUB, NOC)
    response = await stage.get("lan", "/catalog", "noc-ops.noc.example")
    assert [entry["name"] for entry in response.json()["capabilities"]] == [str(APPLY)]
    assert (await stage.get("lan", "/catalog", "gw.east.example")).status_code == 403
    assert (await stage.get("wan", "/catalog", "gw.east.example")).status_code == 404
