"""The lab agent (Phase 6, step 2), asked by the A2A SDK's own client."""

import asyncio
import json
import time

import httpx
import pytest
from a2a.client import A2ACardResolver, ClientConfig, ClientFactory
from a2a.helpers import get_stream_response_text, new_text_message
from a2a.types import (
    CancelTaskRequest,
    GetTaskRequest,
    Role,
    SendMessageRequest,
    TaskState,
)
from hops import AGENT, transport
from sessions import EAST, WEST, address, until
from stage import message, rpc

from abr.agent.server import LabAgent
from abr.config import AgentConfig, Tls
from abr.dataplane.exchange import Wire
from abr.health import AgentMonitor

URL = f"https://agent.{EAST}/"


@pytest.fixture
def config(certificates, tmp_path):
    own = certificates / "ca" / f"agent.{EAST}"
    return AgentConfig(
        name="agent-east",
        gateway=f"gw.{EAST}",
        address=address(EAST),
        port=AGENT,
        tls=Tls(certificate=own / "cert.pem", key=own / "key.pem", ca=own / "ca.pem"),
        executions=tmp_path / "executions.jsonl",
    )


@pytest.fixture
async def agent(config):
    agent = LabAgent(config)
    running = asyncio.create_task(agent.run())
    await asyncio.sleep(0)
    yield agent
    agent.stop()
    await running


@pytest.fixture
async def gateway(certificates, agent):
    """HTTPS with the certificate of the agent's own gateway."""
    there = transport(certificates, EAST)
    async with httpx.AsyncClient(transport=there, headers={"A2A-Version": "1.0"}) as client:
        yield client


@pytest.fixture
async def client(gateway):
    """The SDK's client. The address in the card is replaced, as a gateway does it."""
    card = await A2ACardResolver(gateway, URL).get_agent_card()
    card.supported_interfaces[0].url = URL
    return lambda streaming: ClientFactory(
        ClientConfig(httpx_client=gateway, streaming=streaming)
    ).create(card)


def ask(text, **ids):
    return SendMessageRequest(message=new_text_message(text, role=Role.ROLE_USER, **ids))


async def answers(client, request):
    return [answer async for answer in client.send_message(request)]


def executions(config):
    """What the agent worked on."""
    if not config.executions.exists():
        return []
    return [json.loads(line) for line in config.executions.read_text().splitlines()]


async def test_one_answer(client):
    [answer] = await answers(client(streaming=False), ask("hello"))
    assert answer.task.status.state == TaskState.TASK_STATE_COMPLETED
    assert get_stream_response_text(answer) == "done by agent-east"


async def test_a_stream(client):
    events = await answers(client(streaming=True), ask("hello"))
    kinds = [event.WhichOneof("payload") for event in events]
    assert kinds == ["task", "status_update", "artifact_update", "status_update"]
    assert get_stream_response_text(events[2]) == "done by agent-east"
    assert events[1].status_update.status.state == TaskState.TASK_STATE_WORKING
    assert events[3].status_update.status.state == TaskState.TASK_STATE_COMPLETED


async def test_a_question_and_the_answer(client):
    client = client(streaming=False)
    [answer] = await answers(client, ask("need approval", context_id="mine"))
    task = answer.task
    assert (task.context_id, task.status.state) == ("mine", TaskState.TASK_STATE_INPUT_REQUIRED)
    assert await client.get_task(GetTaskRequest(id=task.id)) == task
    [answer] = await answers(client, ask("need approval, yes", task_id=task.id, context_id="mine"))
    assert (answer.task.id, answer.task.status.state) == (task.id, TaskState.TASK_STATE_COMPLETED)
    assert get_stream_response_text(answer) == "done by agent-east"


async def test_a_task_takes_as_long_as_its_text_says(client):
    started = time.monotonic()
    await answers(client(streaming=False), ask("hello"))
    short = time.monotonic() - started
    await answers(client(streaming=False), ask("add a VLAN work=0.4"))
    assert short < 0.4 <= time.monotonic() - started - short


async def test_it_writes_the_message_down_before_it_works(config, gateway):
    body = rpc("SendStreamingMessage", message("work=0.3"))
    headers = {"ABRP-Requested": "netops.example/change.apply"}
    async with gateway.stream("POST", URL, content=body, headers=headers) as response:
        async for _ in response.aiter_lines():
            [line] = executions(config)  # already there when the first event arrives
            break
    assert abs(line.pop("t") - time.time()) < 5
    assert line == {
        "agent": "agent-east",
        "message": "m-1",
        "capability": "netops.example/change.apply",
    }


async def test_a_task_can_be_canceled(client, config):
    client = client(streaming=True)
    events = client.send_message(ask("work=99"))
    task = (await anext(events)).task
    await until(lambda: executions(config))
    canceled = await client.cancel_task(CancelTaskRequest(id=task.id))
    assert canceled.status.state == TaskState.TASK_STATE_CANCELED
    *_, last = [event async for event in events]  # who listens to it hears it too
    assert last.status_update.status.state == TaskState.TASK_STATE_CANCELED


async def test_what_it_wrote_down_is_still_there_after_a_restart(config, gateway):
    await gateway.post(URL, content=rpc("SendMessage", message()))
    again = LabAgent(config.model_copy(update={"port": AGENT + 1}))
    running = asyncio.create_task(again.run())
    await asyncio.sleep(0)
    again.stop()
    await running
    assert len(executions(config)) == 1


async def test_the_work_goes_on_when_the_connection_breaks(config, gateway):
    """What an unknown outcome is about: nobody hears the answer, but the change was made."""
    body = rpc("SendMessage", message("work=0.3", contextId="mine"))
    with pytest.raises(httpx.ReadTimeout):
        await gateway.post(URL, content=body, timeout=0.15)
    while True:
        response = await gateway.post(URL, content=rpc("ListTasks", {"contextId": "mine"}))
        [task] = response.json()["result"]["tasks"]
        if task["status"]["state"] != "TASK_STATE_WORKING":
            break
        await asyncio.sleep(0.02)
    assert task["status"]["state"] == "TASK_STATE_COMPLETED"
    assert len(executions(config)) == 1


async def test_only_its_own_gateway_may_ask(certificates, config, agent):
    """Tasks are kept apart by the gateways. Whoever goes around them could read all of them."""
    there = transport(certificates, WEST)
    async with httpx.AsyncClient(transport=there) as other:
        for response in (
            await other.post(URL, content=rpc("SendMessage", message())),
            await other.get(URL + ".well-known/agent-card.json"),
        ):
            assert response.status_code == 403
    assert executions(config) == []


async def test_the_card_never_changes(gateway):
    first = await gateway.get(URL + ".well-known/agent-card.json")
    second = await gateway.get(URL + ".well-known/agent-card.json")
    assert first.content == second.content
    card = first.json()
    assert card["name"] == "agent-east"
    assert card["supportedInterfaces"][0]["url"] == f"https://{address(EAST)}:9443/"
    assert card["capabilities"].get("pushNotifications", False) is False


async def test_the_monitor_finds_it(certificates, agent, gateway):
    said = []
    there = transport(certificates, EAST)
    monitor = AgentMonitor(URL, Wire(there), said.append, said.append)
    probing = asyncio.create_task(monitor.run())
    await until(lambda: said)
    assert (said, monitor.up) == (["answers"], True)
    assert monitor.card == (await gateway.get(URL + ".well-known/agent-card.json")).content
    probing.cancel()
    await there.aclose()


async def test_a_request_may_finish_when_the_agent_stops(config, agent, gateway):
    body = rpc("SendMessage", message("work=0.3"))
    asking = asyncio.create_task(gateway.post(URL, content=body))
    await until(lambda: executions(config))
    agent.stop()
    task = (await asking).json()["result"]["task"]
    assert task["status"]["state"] == "TASK_STATE_COMPLETED"
