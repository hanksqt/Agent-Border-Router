"""The load generator (Section 7.6): it sends at fixed times, whatever happens to the answers."""

import asyncio
import json
import time

import httpx
import pytest
from stage import APPLY, task
from typer.testing import CliRunner

from abr.cli import app
from abr.dataplane.errors import Code, jsonrpc_error
from abr.noc.client import NocClient
from abr.noc.load import Plan, load

GATEWAY = "https://gw.noc.example:8443"
URL = f"{GATEWAY}/cap/{APPLY}"
CARD = {
    "name": "agent-east",
    "version": "1.0.0",
    "supportedInterfaces": [{"url": URL, "protocolBinding": "JSONRPC", "protocolVersion": "1.0"}],
}


class Gateway:
    """gw.noc.example. `answer` gets each message and says what comes back, or raises.

    `tasks` is what a question for the tasks of a context brings.
    """

    def __init__(self, answer, tasks=None):
        self.answer, self.cards, self.messages = answer, 0, []
        self.tasks, self.questions, self.paths = tasks, [], set()
        where = httpx.MockTransport(self._handle)
        self.http = httpx.AsyncClient(transport=where, base_url=GATEWAY)

    async def _handle(self, request):
        if request.method == "GET":
            self.cards += 1
            return httpx.Response(200, json=CARD)
        asked = json.loads(await request.aread())
        self.paths.add(request.url.path)
        if asked["method"] == "ListTasks":
            self.questions.append(asked["params"]["contextId"])
            answer = self.tasks
        else:
            self.messages.append(message := asked["params"]["message"])
            answer = await self.answer(message)
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": asked["id"]} | answer)

    async def load(self, *, straight=False, **plan):
        async def soon(seconds):
            """Nobody waits 15 s in a test."""
            await asyncio.sleep(0.3)

        lines = []
        noc = NocClient(self.http, sleep=soon, straight=straight)
        await load(noc, APPLY, Plan(**plan), lines.append)
        return lines


def done(message, by="agent-east", state="TASK_STATE_COMPLETED"):
    answer = task(f"task of {message['contextId']}", message["contextId"], state)
    answer["artifacts"][0]["parts"][0]["text"] = f"done by {by}"
    return {"result": {"task": answer}}


def text(message):
    return message["parts"][0]["text"]


async def test_a_line_for_every_message():
    async def answer(message):
        await asyncio.sleep(0.05)
        return done(message)

    gateway = Gateway(answer)
    before = time.time()
    lines = await gateway.load(rate=50, seconds=0.2, work=0.05)
    assert len(lines) == 10
    assert gateway.cards == 1  # one client for all, or half of the load would be for cards
    sent = {(message["messageId"], message["contextId"]) for message in gateway.messages}
    assert {(line["message"], line["context"]) for line in lines} == sent
    assert len({id for id, _ in sent}) == len({context for _, context in sent}) == 10
    for line in lines:
        assert line["task"] == f"task of {line['context']}"
        assert (line["by"], line["error"], line["why"]) == ("agent-east", None, None)
        assert 0.05 <= line["seconds"] < 0.2
        assert before <= line["planned"] <= line["sent"] <= time.time()
    assert {text(message) for message in gateway.messages} == {"work=0.05"}


async def test_messages_leave_on_time_although_no_answer_comes():
    """The first five never get one. A client that waits would send nothing after them."""
    nobody = asyncio.Event()

    async def answer(message):
        if len(gateway.messages) <= 5:
            await nobody.wait()
        return done(message)

    gateway = Gateway(answer)
    lines = []
    plan = Plan(rate=50, seconds=0.4, work=0)
    loading = asyncio.create_task(load(NocClient(gateway.http), APPLY, plan, lines.append))
    async with asyncio.timeout(2):
        while len(lines) < 15:
            await asyncio.sleep(0.01)
    assert not loading.done()
    nobody.set()
    await loading
    lines.sort(key=lambda line: line["planned"])
    start = lines[0]["planned"]
    planned = [line["planned"] - start for line in lines]
    assert planned == pytest.approx([number / 50 for number in range(20)], abs=0.001)
    assert all(0 <= line["sent"] - line["planned"] < 0.02 for line in lines)
    assert [line["seconds"] > 0.1 for line in lines] == [True] * 5 + [False] * 15


async def test_the_first_message_of_a_long_plan_leaves_on_time():
    """An hour of requests needs a second to prepare, if somebody prepares them all."""

    async def answer(message):
        return done(message)

    lines, client = [], NocClient(Gateway(answer).http)
    plan = Plan(rate=20, seconds=3600, work=0)
    loading = asyncio.create_task(load(client, APPLY, plan, lines.append))
    async with asyncio.timeout(5):
        while not lines:
            await asyncio.sleep(0.01)
    loading.cancel()
    with pytest.raises(asyncio.CancelledError):
        await loading
    assert lines[0]["sent"] - lines[0]["planned"] < 0.02


@pytest.mark.parametrize(
    ("problem", "name", "why"),
    [
        (Code.NO_ROUTE, "NO_ROUTE", "no valid route covers"),
        (Code.OUTCOME_UNKNOWN, "OUTCOME_UNKNOWN", "no answer came"),
        (Code.INTERNAL_ERROR, "InternalError", "Internal error"),
        (Code.TASK_NOT_FOUND, "TaskNotFoundError", "Task not found"),
        (-32099, "JSON-RPC Error -32099", "something new"),
        (httpx.ConnectError("refused"), "ConnectError", "refused"),
        (httpx.ReadError("reset"), "OUTCOME_UNKNOWN", "reset"),
        ("TASK_STATE_FAILED", "TASK_STATE_FAILED", None),
        ("TASK_STATE_REJECTED", "TASK_STATE_REJECTED", None),
    ],
)
async def test_the_name_of_an_error(problem, name, why):
    async def answer(message):
        if isinstance(problem, Exception):
            raise problem
        if isinstance(problem, str):
            return done(message, state=problem)
        if isinstance(problem, Code):
            return jsonrpc_error(1, problem)
        return {"error": {"code": problem, "message": "something new"}}

    [line] = await Gateway(answer).load(rate=10, seconds=0.1, work=0)
    assert line["error"] == name
    assert (why or "") in (line["why"] or "")
    assert line["message"]


async def test_two_messages_of_one_task():
    async def answer(message):
        first = "need approval" in text(message)
        return done(message, state="TASK_STATE_INPUT_REQUIRED") if first else done(message)

    gateway = Gateway(answer)
    lines = await gateway.load(rate=20, seconds=0.2, work=0.01, pause=0.1)
    assert len(lines) == 8
    assert all(line["error"] is None for line in lines)
    tasks = {}
    for line in sorted(lines, key=lambda line: line["planned"]):
        tasks.setdefault(line["task"], []).append(line)
    assert len(tasks) == 4
    for first, second in tasks.values():
        assert second["planned"] - first["planned"] == pytest.approx(0.1, abs=0.001)
        assert first["context"] == second["context"]
        assert 0 <= second["sent"] - second["planned"] < 0.02
    later = [message for message in gateway.messages if "taskId" in message]
    assert {message["taskId"] for message in later} == set(tasks)
    assert {text(message) for message in later} == {"work=0.01"}


@pytest.mark.parametrize("error", ["NO_ROUTE", "TASK_STATE_FAILED"])
async def test_no_second_message_if_the_first_one_failed(error):
    async def answer(message):
        if error == "NO_ROUTE":
            return jsonrpc_error(1, Code.NO_ROUTE)
        return done(message, state=error)

    gateway = Gateway(answer)
    [line] = await gateway.load(rate=10, seconds=0.1, work=0, pause=0.01)
    assert (line["error"], len(gateway.messages)) == (error, 1)


def listed(*states):
    """The answer to ListTasks."""
    return {"result": {"tasks": [task("t-1", "c-1", state) for state in states]}}


@pytest.mark.parametrize(
    ("tasks", "settled"),
    [
        (listed("TASK_STATE_COMPLETED"), "TASK_STATE_COMPLETED"),
        (listed("TASK_STATE_FAILED"), "TASK_STATE_FAILED"),
        (listed("TASK_STATE_CANCELED"), "TASK_STATE_CANCELED"),
        (listed("TASK_STATE_REJECTED"), "TASK_STATE_REJECTED"),
        (listed("TASK_STATE_WORKING"), None),  # that is no answer yet
        (listed("TASK_STATE_INPUT_REQUIRED"), None),
        (listed(), "never done"),
        (jsonrpc_error(1, Code.TASK_OWNER_UNREACHABLE), None),
    ],
)
async def test_the_client_asks_what_became_of_a_request(tasks, settled):
    async def answer(message):
        return jsonrpc_error(1, Code.OUTCOME_UNKNOWN)

    gateway = Gateway(answer, tasks)
    [line] = await gateway.load(rate=10, seconds=0.1, work=0, ask=True)
    assert (line["error"], line["settled"]) == ("OUTCOME_UNKNOWN", settled)
    assert set(gateway.questions) == {line["context"]}
    assert line["seconds"] < 0.3  # until the outcome was unknown, not until the answer


@pytest.mark.parametrize(
    ("ask", "answer"),
    [(False, Code.OUTCOME_UNKNOWN), (True, Code.NO_ROUTE), (True, None)],
)
async def test_nobody_asks_without_need(ask, answer):
    async def say(message):
        return jsonrpc_error(1, answer) if answer else done(message)

    gateway = Gateway(say, listed())
    [line] = await gateway.load(rate=10, seconds=0.1, work=0, ask=ask)
    assert (gateway.questions, "settled" in line) == ([], False)


async def test_straight_to_an_agent():
    """There is no /cap, and its card names an address that nobody has a certificate for."""

    async def answer(message):
        return done(message)

    gateway = Gateway(answer)
    [line] = await gateway.load(rate=10, seconds=0.1, work=0, straight=True)
    assert (line["by"], gateway.cards, gateway.paths) == ("agent-east", 0, {"/"})


async def test_a_clock_that_jumps_makes_messages_look_late(monkeypatch):
    """Whoever reads the lines has to notice, because all other times of a run are wrong too."""

    async def answer(message):
        if len(gateway.messages) == 1:
            now = time.time
            monkeypatch.setattr("abr.noc.load.time.time", lambda: now() + 30)
        return done(message)

    gateway = Gateway(answer)
    first, second = await gateway.load(rate=20, seconds=0.1, work=0)
    assert first["sent"] - first["planned"] < 0.02
    assert second["sent"] - second["planned"] == pytest.approx(30, abs=0.1)


def test_the_command(monkeypatch):
    async def answer(message):
        return done(message)

    gateway = Gateway(answer)
    monkeypatch.setattr("abr.noc.client.to_gateway", lambda file: gateway.http)
    argv = ["noc", "load", str(APPLY), "--rate", "20", "--seconds", "0.2", "--work", "0.03"]
    ran = CliRunner().invoke(app, argv)
    assert (ran.exit_code, ran.stderr) == (0, "")
    lines = [json.loads(line) for line in ran.stdout.splitlines()]
    assert [line["by"] for line in lines] == ["agent-east"] * 4
    assert text(gateway.messages[0]) == "work=0.03"
    assert gateway.paths == {f"/cap/{APPLY}"}


def test_the_command_with_everything(monkeypatch):
    async def answer(message):
        return jsonrpc_error(1, Code.OUTCOME_UNKNOWN)

    async def no_wait(self, name, context):
        return []

    gateway = Gateway(answer)
    monkeypatch.setattr("abr.noc.client.to_gateway", lambda file: gateway.http)
    monkeypatch.setattr(NocClient, "ask", no_wait)
    argv = ["noc", "load", str(APPLY), "--rate", "10", "--seconds", "0.1", "--ask", "--straight"]
    ran = CliRunner().invoke(app, argv)
    assert (ran.exit_code, ran.stderr) == (0, "")
    [line] = [json.loads(line) for line in ran.stdout.splitlines()]
    assert (line["settled"], gateway.paths) == ("never done", {"/"})


def test_without_a_route_the_command_sends_nothing(monkeypatch):
    http = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(404)), base_url=GATEWAY
    )
    monkeypatch.setattr("abr.noc.client.to_gateway", lambda file: http)
    ran = CliRunner().invoke(app, ["noc", "load", str(APPLY)])
    assert (ran.exit_code, ran.stdout) == (1, "")
    assert "404" in ran.stderr
