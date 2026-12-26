"""The lab agent (Phase 6, step 2), asked by the A2A SDK's own client."""

import asyncio
import time
from contextlib import asynccontextmanager
from pathlib import Path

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

from abr import jsonl
from abr.agent import server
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
        tasks=tmp_path / "tasks.jsonl",
    )


@pytest.fixture
async def agent(config):
    async with started(config) as agent:
        yield agent


@asynccontextmanager
async def started(config):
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
    return list(jsonl.read(config.executions))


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


async def test_a_question_and_the_answer(client, caplog):
    client = client(streaming=False)
    [answer] = await answers(client, ask("need approval", context_id="mine"))
    task = answer.task
    assert (task.context_id, task.status.state) == ("mine", TaskState.TASK_STATE_INPUT_REQUIRED)
    assert await client.get_task(GetTaskRequest(id=task.id)) == task
    [answer] = await answers(client, ask("need approval, yes", task_id=task.id, context_id="mine"))
    assert (answer.task.id, answer.task.status.state) == (task.id, TaskState.TASK_STATE_COMPLETED)
    assert get_stream_response_text(answer) == "done by agent-east"
    assert caplog.records == []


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


# After a crash. Whoever asks takes an empty list as "never done" (Section 3.20)


@pytest.fixture
async def after(certificates, config):
    """The same agent again, on another port. What the first one still does, it cannot know."""
    config = config.model_copy(update={"port": AGENT + 1})
    there = transport(certificates, EAST, lambda name: (address(EAST), AGENT + 1))

    @asynccontextmanager
    async def restarted():
        async with started(config), httpx.AsyncClient(transport=there) as client:
            client.headers["A2A-Version"] = "1.0"
            yield client

    return restarted


async def in_context(gateway, context):
    """What the list says about it."""
    response = await gateway.post(URL, content=rpc("ListTasks", {"contextId": context}))
    return [
        (task["status"]["state"], task["status"].get("message", {}).get("parts"))
        for task in response.json()["result"]["tasks"]
    ]


async def test_what_it_did_is_still_known_after_a_restart(config, gateway, after):
    answer = await gateway.post(URL, content=rpc("SendMessage", message(contextId="mine")))
    done, kept = answer.json()["result"]["task"], list(jsonl.read(config.tasks))
    async with after() as client:
        response = await client.post(URL, content=rpc("GetTask", {"id": done["id"]}))
        assert response.json()["result"] == done
        assert await in_context(client, "mine") == [("TASK_STATE_COMPLETED", None)]
    assert len(executions(config)) == 1
    assert list(jsonl.read(config.tasks)) == kept[-1:]


async def test_a_start_keeps_one_line_for_each_task(config, gateway, after):
    """Or it takes longer with every task there ever was."""
    for context in "one", "two":
        await gateway.post(URL, content=rpc("SendMessage", message(contextId=context)))
    assert len(list(jsonl.read(config.tasks))) > 2
    async with after():
        kept = [(line["contextId"], line["status"]["state"]) for line in jsonl.read(config.tasks)]
    assert kept == [("one", "TASK_STATE_COMPLETED"), ("two", "TASK_STATE_COMPLETED")]


async def test_the_oldest_tasks_go_and_then_an_empty_list_would_be_a_lie(
    config, gateway, after, monkeypatch
):
    """It would say that nothing was done."""
    monkeypatch.setattr(server, "KEPT", 2)
    for context in "one", "two":
        await gateway.post(URL, content=rpc("SendMessage", message(contextId=context)))
    async with after() as client:
        for one in gateway, client:
            assert await in_context(one, "never") == []  # so far nothing had to go
    await gateway.post(URL, content=rpc("SendMessage", message(contextId="three")))

    async def look(client):
        for context in "two", "three":
            assert await in_context(client, context) == [("TASK_STATE_COMPLETED", None)]
        for context in "one", "never":
            answer = await client.post(URL, content=rpc("ListTasks", {"contextId": context}))
            assert answer.json()["error"]["code"] == -32001
        canceled = {"status": "TASK_STATE_CANCELED"}  # none of those that it knows
        for filters, count in ({}, 2), (canceled, 0), ({"contextId": "two", **canceled}, 0):
            answer = await client.post(URL, content=rpc("ListTasks", filters))
            assert answer.json()["result"]["totalSize"] == count

    await look(gateway)
    for _ in range(2):  # the first restart finds three tasks in the file, the second one two
        async with after() as client:
            await look(client)
    async with after() as client:
        for context in "four", "five":
            await client.post(URL, content=rpc("SendMessage", message(contextId=context)))
        answer = await client.post(URL, content=rpc("ListTasks", {}))
        kept = {task["contextId"] for task in answer.json()["result"]["tasks"]}
        assert kept == {"four", "five"}


INTERRUPTED = ("TASK_STATE_FAILED", [{"text": "The agent stopped before this was done"}])


async def test_a_task_that_was_interrupted_has_failed(gateway, after):
    with pytest.raises(httpx.ReadTimeout):
        body = rpc("SendMessage", message("work=99", contextId="mine"))
        await gateway.post(URL, content=body, timeout=0.2)
    assert await in_context(gateway, "mine") == [("TASK_STATE_WORKING", None)]
    async with after() as client:
        assert await in_context(client, "mine") == [INTERRUPTED]


async def test_so_has_one_that_had_not_begun(config, gateway, after):
    """The SDK writes this state just before it marks a task as failed."""
    status = {"state": "TASK_STATE_SUBMITTED"}
    jsonl.write(config.tasks, [{"id": "t-1", "contextId": "mine", "status": status}])
    async with after() as client:
        assert await in_context(client, "mine") == [INTERRUPTED]


async def test_a_question_is_still_open_after_a_restart(gateway, after):
    answer = await gateway.post(URL, content=rpc("SendMessage", message("need approval")))
    task = answer.json()["result"]["task"]
    async with after() as client:
        ids = {"messageId": "m-2", "taskId": task["id"], "contextId": task["contextId"]}
        answer = await client.post(URL, content=rpc("SendMessage", message("yes", **ids)))
        assert answer.json()["result"]["task"]["status"]["state"] == "TASK_STATE_COMPLETED"


@pytest.mark.parametrize("text", ["work=99", "need approval"])
async def test_a_task_is_known_before_its_work_begins(config, gateway, text):
    """Here the work cannot begin, because it cannot be written down."""
    unwritable(config.executions)
    answer = await gateway.post(URL, content=rpc("SendMessage", message(text)))
    assert "error" in answer.json()
    first, *_, last = (line["status"]["state"] for line in jsonl.read(config.tasks))
    assert (first, last) == ("TASK_STATE_WORKING", "TASK_STATE_FAILED")


async def test_a_task_that_cannot_be_kept_is_not_done(config, gateway):
    unwritable(config.tasks)
    answer = await gateway.post(URL, content=rpc("SendMessage", message(contextId="mine")))
    assert "error" in answer.json()
    assert (executions(config), await in_context(gateway, "mine")) == ([], [])


@pytest.mark.parametrize("key", ["executions", "tasks"])
async def test_a_file_that_cannot_be_written_is_found_at_the_start(config, key):
    with pytest.raises(OSError, match="No space left"):
        await LabAgent(config.model_copy(update={key: Path("/dev/full")})).run()


def unwritable(file):
    file.unlink()
    file.mkdir()


async def test_a_line_that_broke_off_does_no_harm(config, gateway, after):
    await gateway.post(URL, content=rpc("SendMessage", message(contextId="mine")))
    with config.tasks.open("a") as file:
        file.write('\n{"id": "x", "contextId": "mi')  # the line break always comes first
    async with after() as client:
        assert await in_context(client, "mine") == [("TASK_STATE_COMPLETED", None)]
        await client.post(URL, content=rpc("SendMessage", message(contextId="next")))
    async with after() as client:
        assert await in_context(client, "next") == [("TASK_STATE_COMPLETED", None)]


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
