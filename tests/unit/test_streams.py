"""Answers that come in pieces (SendStreamingMessage and SubscribeToTask)."""

import asyncio
import json

import pytest
from hops import STREAM, STREAM_END, chunk, says
from network import EAST, HUB, NOC
from stage import APPLY, DIAG, Stage, error_of, failed, message, rpc, task

from abr.dataplane import forward
from abr.dataplane.errors import Code

STATUS = {"taskId": "t-1", "contextId": "c-1", "status": {"state": "TASK_STATE_WORKING"}}
ARTIFACT = {"taskId": "t-1", "contextId": "c-1", "artifact": {"artifactId": "a-1"}}


def event(result):
    """As the SDK's server writes it."""
    answer = {"result": result, "id": 1, "jsonrpc": "2.0"}
    return f"data: {json.dumps(answer)}\r\n\r\n".encode()


EVENTS = [
    event({"task": task(state="TASK_STATE_SUBMITTED")}),
    event({"statusUpdate": STATUS}),
    b": ping - 2026-12-26 10:00:15\r\n\r\n",
    event({"artifactUpdate": ARTIFACT}),
]
HEAD = STREAM.replace(
    b"\r\n\r\n", b"\r\ncache-control: no-store\r\nabrp-served-by: east.example\r\n\r\n"
)


@pytest.fixture
async def stage(certificates, tmp_path, monkeypatch):
    monkeypatch.setattr(forward, "WAITS", (0.001, 0.001, 0.001))
    stage = Stage(certificates, tmp_path)
    yield stage
    await stage.transport.aclose()


def streams(*events, end=STREAM_END):
    """A whole stream, or without an end one that breaks."""

    async def answer(asked, writer):
        writer.write(HEAD + b"".join(map(chunk, events)) + end)
        await writer.drain()
        if not end:
            writer.close()

    return answer


def last_error(body):
    """The code in the last event, if it is the one that a gateway adds."""
    last = body.split(b"\r\n\r\n")[-2]
    assert last.startswith(b"event: error\r\ndata: ")
    return json.loads(last.partition(b"data: ")[2])["error"]["code"]


@pytest.mark.parametrize("method", ["SendStreamingMessage", "SubscribeToTask"])
async def test_a_stream_goes_on_octet_by_octet(stage, method):
    stage.owners.remember("task", "t-1", "lan/noc-ops", EAST, APPLY)
    params = message() if method == "SendStreamingMessage" else {"id": "t-1"}
    async with stage.hop(EAST, streams(*EVENTS)):
        response = await stage.client(method, params)
    assert response.content == b"".join(EVENTS)
    assert response.headers["content-type"] == "text/event-stream"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["abrp-served-by"] == EAST


async def test_every_event_arrives_at_once(stage):
    """The next one is only sent after the client has seen the one before, and knows its task."""
    seen = asyncio.Event()

    async def answer(asked, writer):
        writer.write(HEAD)
        for piece in EVENTS:
            writer.write(chunk(piece))
            await asyncio.wait_for(seen.wait(), 5)
            seen.clear()
        writer.write(STREAM_END)

    async with stage.hop(EAST, answer), stage.listening() as client:
        body = rpc("SendStreamingMessage", message())
        async with client.stream("POST", f"/cap/{APPLY}", content=body) as response:
            pieces = []
            async for piece in response.aiter_raw():
                assert stage.owners.find("task", "t-1", "lan/noc-ops", APPLY)
                pieces.append(piece)
                seen.set()
    assert pieces == EVENTS


async def test_a_task_that_only_shows_up_later_is_noted_too(stage):
    later = [event({"message": {"messageId": "m", "contextId": "c-9"}}), *EVENTS]
    async with stage.hop(EAST, streams(*later)):
        await stage.client("SendStreamingMessage", message())
    for kind, id in (("context", "c-9"), ("task", "t-1"), ("context", "c-1")):
        assert stage.owners.find(kind, id, "lan/noc-ops", APPLY)


async def test_a_stream_that_breaks_says_so_and_is_not_repeated(stage):
    """Not even for a safe capability, because the client already has a part of the answer."""
    async with stage.hop(HUB, streams(*EVENTS[:2], end=b"")) as hub:
        response = await stage.client("SendStreamingMessage", message(), DIAG)
    assert response.content.startswith(b"".join(EVENTS[:2]))
    assert last_error(response.content) == Code.OUTCOME_UNKNOWN
    assert len(hub.asked) == 1
    [logged] = stage.log.of("request_failed")
    assert (logged["reason"], logged["via"]) == ("OUTCOME_UNKNOWN", HUB)


async def test_a_stream_that_breaks_inside_an_event(stage):
    async with stage.hop(EAST, streams(EVENTS[0], EVENTS[1][:20], end=b"")):
        response = await stage.client("SendStreamingMessage", message())
    assert response.content.startswith(EVENTS[0] + b"event: error\r\n")  # nothing of the half one


async def test_only_one_gateway_adds_the_error(certificates, tmp_path, stage):
    """gw-hub adds it, gw-noc passes it on like any other event."""
    hub = Stage(certificates, tmp_path, HUB, stage.net)
    async with stage.hop(EAST, streams(EVENTS[0], end=b"")):
        broken = await hub.neighbor(NOC, "SendStreamingMessage", message(), abrp_origin=EAST)
    async with stage.hop(
        EAST, streams(*[e + b"\r\n\r\n" for e in broken.content.split(b"\r\n\r\n")[:-1]])
    ):
        response = await stage.client("SendStreamingMessage", message())
    assert response.content == broken.content
    assert response.content.count(b"event: error") == 1
    await hub.transport.aclose()


@pytest.mark.parametrize("nothing", [streams(end=b""), streams()], ids=["breaks", "empty"])
async def test_a_stream_without_any_event(stage, nothing):
    """The client has seen nothing yet, so this is an unknown outcome like any other."""
    async with stage.hop(EAST, nothing) as east:
        response = await stage.client("SendStreamingMessage", message())
        assert error_of(response) == Code.OUTCOME_UNKNOWN
        assert response.headers["content-type"] == "application/json"
    assert len(east.asked) == 1
    async with stage.hop(HUB, nothing) as hub:
        response = await stage.client("SendStreamingMessage", message(), DIAG)
        assert error_of(response) == Code.OUTCOME_UNKNOWN
    assert len(hub.asked) == 4


async def test_an_error_instead_of_a_stream(stage):
    async with stage.hop(EAST, says(failed(-32004, by=EAST))):
        assert error_of(await stage.client("SendStreamingMessage", message())) == -32004


async def test_a_stream_that_nobody_asked_for_is_no_answer(stage):
    """Else the answer to ListTasks could come past the filter."""
    async with stage.hop(EAST, streams(*EVENTS)):
        for method, params in (("SendMessage", message()), ("ListTasks", {})):
            assert error_of(await stage.client(method, params)) == Code.OUTCOME_UNKNOWN


async def test_the_target_is_declared_down_in_the_middle(stage):
    async def answer(asked, writer):
        writer.write(HEAD + chunk(EVENTS[0]))
        await writer.drain()
        await asyncio.sleep(0.05)
        stage.wire.gone(f"gw.{EAST}")
        await asyncio.sleep(3600)

    async with stage.hop(EAST, answer):
        response = await asyncio.wait_for(stage.client("SendStreamingMessage", message()), 2)
    assert last_error(response.content) == Code.OUTCOME_UNKNOWN


async def test_a_client_that_leaves(stage):
    """The next hop learns it, so the agent can stop."""
    left = asyncio.Event()

    async def answer(asked, writer):
        writer.write(HEAD)
        while not writer.is_closing():
            writer.write(chunk(EVENTS[0]))
            await asyncio.sleep(0.01)
        left.set()

    async with stage.hop(EAST, answer), stage.listening() as client:
        body = rpc("SendStreamingMessage", message())
        async with client.stream("POST", f"/cap/{APPLY}", content=body) as response:
            await anext(response.aiter_raw())
            assert not left.is_set()
        await asyncio.wait_for(left.wait(), 2)
