"""The client side: one request, and the question after an unknown outcome (Section 3.20)."""

import json
import uuid

import httpx
import pytest
from a2a.client import A2AClientError
from a2a.types import TaskState
from a2a.utils.errors import TaskNotFoundError
from stage import APPLY, task
from typer.testing import CliRunner

from abr.cli import app
from abr.dataplane.errors import Code, jsonrpc_error
from abr.noc.client import NocClient, OutcomeUnknown, new_context, settled_in

NOW = 1_800_000_000.0
GATEWAY = "https://gw.noc.example:8443"
URL = f"{GATEWAY}/cap/{APPLY}"
CARD = {
    "name": "agent-east",
    "description": "Waits a moment and says who did the work",
    "version": "1.0.0",
    "supportedInterfaces": [{"url": URL, "protocolBinding": "JSONRPC", "protocolVersion": "1.0"}],
    "capabilities": {"streaming": True, "pushNotifications": False, "extendedAgentCard": False},
    "defaultInputModes": ["text/plain"],
    "defaultOutputModes": ["text/plain"],
    "skills": [{"id": "work", "name": "Work", "description": "Works", "tags": ["lab"]}],
}


def result(**fields):
    return {"jsonrpc": "2.0", "id": 1, "result": fields}


def listed(*tasks):
    return result(tasks=list(tasks), pageSize=50, totalSize=len(tasks), nextPageToken="")


def failure(code, why=""):
    return jsonrpc_error(1, code, why)


class Gateway:
    """gw.noc.example with prepared answers in turn, and a clock that only moves by waiting."""

    def __init__(self, *answers, card=CARD, now=NOW):
        self.answers, self.card, self.now = list(answers), card, now
        self.asked, self.waits = [], []
        http = httpx.AsyncClient(transport=httpx.MockTransport(self._answer), base_url=GATEWAY)
        self.client = NocClient(http, clock=lambda: self.now, sleep=self._sleep)

    async def _sleep(self, seconds):
        self.waits.append(seconds)
        self.now += seconds

    async def _answer(self, request):
        if request.method == "GET":
            assert str(request.url) == f"{URL}/.well-known/agent-card.json"
            return httpx.Response(200, json=self.card) if self.card else httpx.Response(404)
        assert str(request.url) == URL
        self.asked.append((request.headers, json.loads(await request.aread())))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer if isinstance(answer, httpx.Response) else httpx.Response(200, json=answer)


# Sending


async def test_a_request_carries_its_own_context_and_start_limit():
    gateway = Gateway(result(task=task()))
    answer = await gateway.client.send(APPLY, "add a VLAN", "my-context")
    [(headers, asked)] = gateway.asked
    assert asked["method"] == "SendMessage"
    assert asked["params"]["message"]["contextId"] == "my-context"
    assert asked["params"]["message"]["role"] == "ROLE_USER"
    assert [part["text"] for part in asked["params"]["message"]["parts"]] == ["add a VLAN"]
    assert headers["abrp-start-by"] == "1800000010000"
    assert headers["a2a-version"] == "1.0"
    assert answer.task.status.state == TaskState.TASK_STATE_COMPLETED


async def test_two_requests_have_two_message_ids():
    gateway = Gateway(result(task=task()), result(task=task()))
    for _ in range(2):
        await gateway.client.send(APPLY, "add a VLAN", "my-context")
    first, second = (asked["params"]["message"]["messageId"] for _, asked in gateway.asked)
    assert first != second


@pytest.mark.parametrize(
    "answer",
    [
        failure(Code.OUTCOME_UNKNOWN),
        httpx.ReadTimeout("silence"),
        httpx.WriteTimeout("stuck"),
        httpx.ReadError("reset"),
        httpx.WriteError("reset"),
        httpx.RemoteProtocolError("gone without an answer"),
        httpx.Response(500, text="Internal Server Error"),
        httpx.Response(200, text="<html>"),
    ],
    ids=lambda answer: type(answer).__name__,
)
async def test_in_doubt_the_outcome_is_unknown(answer):
    with pytest.raises(OutcomeUnknown):
        await Gateway(answer).client.send(APPLY, "add a VLAN", "my-context")


NOTHING_DONE = (
    Code.NO_ROUTE,
    Code.NEXT_HOP_UNREACHABLE,
    Code.LOOP_DETECTED,
    Code.NOT_PERMITTED,
    Code.TOO_LATE,
    Code.INTERNAL_ERROR,  # the gateway could not write down who asks, so it sent nothing
)


@pytest.mark.parametrize(
    "answer",
    [
        *(failure(code) for code in NOTHING_DONE),
        failure(Code.TASK_NOT_FOUND),
        httpx.ConnectError("refused"),
        httpx.ConnectTimeout("nobody there"),
        httpx.PoolTimeout("no free connection"),
        httpx.Response(413, text="the request has more than 1 MiB"),
    ],
    ids=lambda answer: str(getattr(answer, "status_code", type(answer).__name__)),
)
async def test_a_clear_no_is_no_unknown_outcome(answer):
    with pytest.raises(Exception) as failed:  # noqa: PT011
        await Gateway(answer).client.send(APPLY, "add a VLAN", "my-context")
    assert not isinstance(failed.value, OutcomeUnknown)
    assert type(failed.value).__module__.startswith("a2a.")


async def test_the_reason_comes_through():
    with pytest.raises(OutcomeUnknown, match="OUTCOME_UNKNOWN: the request was sent"):
        await Gateway(failure(Code.OUTCOME_UNKNOWN)).client.send(APPLY, "x", "my-context")
    with pytest.raises(A2AClientError, match="NO_ROUTE: no valid route"):
        await Gateway(failure(Code.NO_ROUTE)).client.send(APPLY, "x", "my-context")
    with pytest.raises(TaskNotFoundError):
        await Gateway(failure(Code.TASK_NOT_FOUND)).client.send(APPLY, "x", "my-context")


async def test_without_a_card_nothing_is_sent():
    gateway = Gateway(card=None)
    with pytest.raises(A2AClientError, match="404"):
        await gateway.client.send(APPLY, "add a VLAN", "my-context")
    assert gateway.asked == []


# Asking what became of it


def made_at(seconds):
    """A context id that was made at this time."""
    ms = int(seconds * 1000)
    return str(uuid.UUID(int=ms << 80 | 7 << 76 | 0b10 << 62 | 12345))


@pytest.mark.parametrize(
    ("context", "seconds"),
    [
        (made_at(NOW), 15),
        (made_at(NOW - 4), 11),
        (made_at(NOW - 15), 0),
        (made_at(NOW - 1000), 0),
        (made_at(NOW + 60), 15),  # our clock went back. Nobody can start it 15 s from now either
        ("6ba7b810-9dad-11d1-80b4-00c04fd430c8", 15),  # version 1 has a time too, but another one
        ("00000001-0000-4000-8000-000000000001", 15),  # version 4 has random bits there
        ("my-context", 15),
    ],
)
def test_the_context_id_says_how_long_a_gateway_may_still_start_it(context, seconds):
    assert settled_in(context, NOW) == pytest.approx(seconds)


def test_a_new_context_id_holds_its_time(monkeypatch):
    import time

    before = time.time()
    context = new_context()
    assert before - 0.001 <= uuid.UUID(context).time / 1000 <= time.time() + 0.001
    assert context != new_context()


async def test_a_listed_task_is_the_answer():
    context = made_at(NOW - 4)
    gateway = Gateway(listed(task("t-1", context)))
    [found] = await gateway.client.ask(APPLY, context)
    assert (found.id, found.status.state) == ("t-1", TaskState.TASK_STATE_COMPLETED)
    assert found.artifacts[0].parts[0].text == "done"
    assert gateway.waits == [pytest.approx(11)]
    [(_, asked)] = gateway.asked
    assert asked["method"] == "ListTasks"
    assert asked["params"] == {"contextId": context, "includeArtifacts": True}


async def test_two_empty_lists_mean_that_it_was_never_done():
    gateway = Gateway(listed(), listed())
    assert await gateway.client.ask(APPLY, made_at(NOW - 15)) == []
    assert gateway.waits == [0, 5]


async def test_an_agent_that_was_frozen_may_have_it_the_second_time():
    context = made_at(NOW - 15)
    gateway = Gateway(listed(), listed(task("t-1", context, "TASK_STATE_WORKING")))
    [found] = await gateway.client.ask(APPLY, context)
    assert found.status.state == TaskState.TASK_STATE_WORKING


@pytest.mark.parametrize(
    "answers",
    [
        [failure(Code.TASK_OWNER_UNREACHABLE)],
        [listed(), failure(Code.TASK_OWNER_UNREACHABLE)],
        [listed(), httpx.ReadTimeout("silence")],
    ],
)
async def test_an_error_is_no_empty_list(answers):
    with pytest.raises(A2AClientError):
        await Gateway(*answers).client.ask(APPLY, made_at(NOW - 15))


async def test_the_question_waits_before_it_needs_a_route():
    """The owner may come back while we wait."""
    gateway = Gateway(listed(), listed(), card=None)

    async def sleep(seconds):
        gateway.card = CARD

    gateway.client = NocClient(gateway.client.http, clock=lambda: NOW, sleep=sleep)
    assert await gateway.client.ask(APPLY, made_at(NOW)) == []


# What a person sees


@pytest.fixture
def typed(monkeypatch):
    def run(gateway, *argv):
        monkeypatch.setattr("abr.noc.client.to_gateway", lambda file: gateway.client.http)
        done = CliRunner().invoke(app, ["noc", *argv])
        return done.exit_code, done.stdout, done.stderr

    return run


def test_the_answer_of_an_agent_without_tasks(typed):
    parts = [{"text": "nothing to do"}]
    gateway = Gateway(result(message={"messageId": "m-2", "role": "ROLE_AGENT", "parts": parts}))
    code, out, _ = typed(gateway, "send", str(APPLY), "add a VLAN")
    assert (code, out.splitlines()[1:]) == (0, ["answer:       nothing to do"])


def test_everything_an_agent_says_about_a_task(typed):
    context = made_at(1_700_000_000)  # in 2023, so there is nothing to wait for
    done = task("t-1", context, "TASK_STATE_INPUT_REQUIRED")
    done["artifacts"].append({"artifactId": "a-2", "parts": [{"text": "by me"}]})
    parts = [{"text": "Shall I go on?"}]
    done["status"]["message"] = {"messageId": "m-2", "role": "ROLE_AGENT", "parts": parts}
    code, out, err = typed(Gateway(listed(done)), "ask", str(APPLY), context)
    assert (code, err) == (0, "")
    assert out == "state:        input required\nanswer:       done\nby me\nShall I go on?\n"


def test_nobody_else_controls_our_terminal(typed):
    done = task()
    done["artifacts"][0]["parts"][0]["text"] = "\x1b[2Jdone\r\x9b1m \u202e"
    _, out, _ = typed(Gateway(result(task=done)), "send", str(APPLY), "add a VLAN")
    assert out.splitlines()[2:] == ["answer:       \ufffd[2Jdone\ufffd\ufffd1m \ufffd"]
    for code, exit_code in ((Code.NO_ROUTE, 1), (Code.OUTCOME_UNKNOWN, 3)):
        gateway = Gateway(failure(code, "\x1b[2J"))
        answer = typed(gateway, "send", str(APPLY), "add a VLAN")
        assert answer[0] == exit_code
        assert "\ufffd[2J" in answer[2]
        assert "\x1b" not in answer[2]
