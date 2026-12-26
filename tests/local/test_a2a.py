"""An unmodified A2A client in one domain and unmodified agents in others (Phase 6, step 11).

Only the gateways in between know about ABRP.
"""

import asyncio

import pytest
from a2a.client import AgentCardResolutionError, ClientConfig, create_client
from a2a.helpers import get_stream_response_text, new_text_message
from a2a.types import (
    AgentCard,
    AgentCardSignature,
    CancelTaskRequest,
    GetTaskRequest,
    ListTasksRequest,
    Role,
    SendMessageRequest,
    SubscribeToTaskRequest,
    TaskState,
)
from a2a.utils.errors import A2AError, TaskNotFoundError
from lab import APPLY, DIAG, Lab
from sessions import EAST, HUB, NOC, WEST, until

from abr.dataplane.forward import Forwarder
from abr.names import Capability
from abr.noc.client import NocClient, OutcomeUnknown, new_context


@pytest.fixture
async def lab(tmp_path, certificates):
    async with Lab(tmp_path, certificates, HUB, EAST, WEST, NOC) as lab:
        yield lab


@pytest.fixture
async def http(lab):
    async with lab.client() as client:
        yield client


def connect(http, name=APPLY, streaming=False):
    """All that an A2A client gets is the URL of its own gateway with the name of a capability."""
    url = f"https://gw.{NOC}:8443/cap/{name}"
    return create_client(url, ClientConfig(httpx_client=http, streaming=streaming))


async def send(client, text, **ids):
    message = new_text_message(text, role=Role.ROLE_USER, **ids)
    return [event async for event in client.send_message(SendMessageRequest(message=message))]


async def ask_for_approval(client):
    """A task that waits for its client."""
    [answer] = await send(client, "need approval")
    assert answer.task.status.state == TaskState.TASK_STATE_INPUT_REQUIRED
    return answer.task


async def approve(client, task):
    [answer] = await send(client, "yes", task_id=task.id, context_id=task.context_id)
    assert answer.task.id == task.id
    assert answer.task.status.state == TaskState.TASK_STATE_COMPLETED
    return get_stream_response_text(answer)


async def test_the_card(tmp_path, certificates, monkeypatch):
    """The agent signs its card. Nobody else can, so an edited one has no signature."""

    def signed(**fields):
        return AgentCard(**fields, signatures=[AgentCardSignature(protected="x", signature="y")])

    monkeypatch.setattr("abr.agent.server.AgentCard", signed)
    async with Lab(tmp_path, certificates, HUB, EAST, NOC) as lab, lab.client() as http:
        card = (await connect(http))._card
        assert card.name == "agent-east"
        [interface] = card.supported_interfaces
        assert interface.url == f"https://gw.{NOC}:8443/cap/{APPLY}"
        assert not card.signatures
        assert card.capabilities.streaming


async def test_a_transit_that_changes_the_card(lab, http, monkeypatch):
    """East has signed its digest along with the route."""
    honest = Forwarder._raw_card

    async def lies(self, *args):
        card = await honest(self, *args)
        return card.replace(b"agent-east", b"agent-evil") if self._domain == HUB else card

    lab.gateway(NOC).sessions.shut(EAST)
    await until(lambda: lab.path(NOC) == [HUB, EAST])
    assert (await connect(http))._card.name == "agent-east"
    monkeypatch.setattr(Forwarder, "_raw_card", lies)
    with pytest.raises(AgentCardResolutionError, match="502"):
        await connect(http)
    [event] = lab.events(NOC, "request_failed")
    assert event["reason"] == "CARD_DIGEST_MISMATCH"


async def test_one_answer(lab, http):
    [answer] = await send(await connect(http), "add a VLAN")
    assert answer.task.status.state == TaskState.TASK_STATE_COMPLETED
    assert get_stream_response_text(answer) == "done by agent-east"
    assert len(lab.executions(EAST)) == 1


async def test_a_stream(http):
    events = await send(await connect(http, streaming=True), "add a VLAN")
    kinds = [event.WhichOneof("payload") for event in events]
    assert kinds == ["task", "status_update", "artifact_update", "status_update"]
    assert events[-1].status_update.status.state == TaskState.TASK_STATE_COMPLETED


async def test_a_question_and_the_answer(http):
    client = await connect(http)
    task = await ask_for_approval(client)
    assert (await client.get_task(GetTaskRequest(id=task.id))) == task
    assert await approve(client, task) == "done by agent-east"
    done = await client.get_task(GetTaskRequest(id=task.id))
    assert done.status.state == TaskState.TASK_STATE_COMPLETED


async def test_the_other_methods(http):
    """Somebody looks at a task that runs, and stops it."""
    client = await connect(http, streaming=True)
    message = new_text_message("work=30", role=Role.ROLE_USER, context_id="mine")
    events = client.send_message(SendMessageRequest(message=message))
    task = (await anext(events)).task
    watching = client.subscribe(SubscribeToTaskRequest(id=task.id))
    assert (await anext(watching)).task.id == task.id
    [listed] = (await client.list_tasks(ListTasksRequest(context_id="mine"))).tasks
    assert listed.id == task.id
    canceled = await client.cancel_task(CancelTaskRequest(id=task.id))
    assert canceled.status.state == TaskState.TASK_STATE_CANCELED
    for stream in events, watching:
        last = [event async for event in stream][-1]
        assert last.status_update.status.state == TaskState.TASK_STATE_CANCELED


async def test_the_path_changes_and_the_task_stays(lab, http):
    client = await connect(http)
    task = await ask_for_approval(client)
    assert lab.path(NOC) == [EAST]
    lab.gateway(NOC).sessions.shut(EAST)
    await until(lambda: lab.path(NOC) == [HUB, EAST])
    assert await approve(client, task) == "done by agent-east"


async def test_the_owner_is_gone(lab, http):
    """West offers the same and gets new requests, but it knows nothing about the old task."""
    client = await connect(http)
    task = await ask_for_approval(client)
    await lab.stop(EAST)
    await until(lambda: lab.path(NOC) == [HUB, WEST])
    with pytest.raises(A2AError, match="-31504: TASK_OWNER_UNREACHABLE"):
        await approve(client, task)
    [answer] = await send(client, "add a VLAN")
    assert get_stream_response_text(answer) == "done by agent-west"
    assert len(lab.executions(WEST)) == 1


async def test_two_clients_of_one_domain(lab, http):
    ops = await connect(http)
    mine = await ask_for_approval(ops)
    async with lab.client("noc-guest") as other:
        guest = await connect(other)
        with pytest.raises(TaskNotFoundError):
            await guest.get_task(GetTaskRequest(id=mine.id))
        with pytest.raises(TaskNotFoundError):
            await guest.cancel_task(CancelTaskRequest(id=mine.id))
        with pytest.raises(TaskNotFoundError):
            await approve(guest, mine)
        theirs = await ask_for_approval(guest)
        for client, task in (ops, mine), (guest, theirs):
            listed = await client.list_tasks(ListTasksRequest())
            assert ([one.id for one in listed.tasks], listed.total_size) == ([task.id], 1)
    assert await approve(ops, mine) == "done by agent-east"


async def test_both_gateways_restart(lab, http):
    client = await connect(http)
    task = await ask_for_approval(client)
    for domain in EAST, NOC:
        await lab.stop(domain)
    for domain in EAST, NOC:
        lab.start(domain)
    await until(lambda: lab.path(NOC) == [EAST])
    assert (await client.get_task(GetTaskRequest(id=task.id))) == task
    assert await approve(client, task) == "done by agent-east"


async def test_asking_after_an_unknown_outcome(lab, http):
    """The session to east ends while its agent works, and the way over hub leads to the answer."""
    waits = []

    async def shorter(seconds):
        waits.append(seconds)
        await asyncio.sleep(1)

    noc, name, context = NocClient(http, sleep=shorter), Capability.parse(APPLY), new_context()
    sending = asyncio.create_task(noc.send(name, "work=0.5", context))
    await until(lambda: lab.executions(EAST))
    lab.gateway(NOC).sessions.shut(EAST)
    with pytest.raises(OutcomeUnknown):
        await sending
    [task] = await noc.ask(name, context)
    assert task.status.state == TaskState.TASK_STATE_COMPLETED
    assert task.artifacts[0].parts[0].text == "done by agent-east"
    assert waits == [pytest.approx(15, abs=1)]
    assert (len(lab.executions(EAST)), lab.executions(WEST)) == (1, [])


async def test_a_safe_capability_is_asked_again(lab, http):
    """The same accident with a capability that only reads: the client gets its answer."""
    client = await connect(http, DIAG)
    asking = asyncio.create_task(send(client, "work=0.5"))
    await until(lambda: lab.executions(HUB))
    lab.gateway(NOC).sessions.shut(HUB)
    lab.gateway(NOC).sessions.open(HUB)
    [answer] = await asking
    assert get_stream_response_text(answer) == "done by agent-hub"
    assert len(lab.executions(HUB)) == 2
