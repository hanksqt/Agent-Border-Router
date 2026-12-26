"""The agent monitor (Section 3.12): when an agent counts as up, and when as down."""

import asyncio
import json

import pytest
from hops import Hop, http, says, transport
from sessions import EAST, until

from abr import health
from abr.dataplane.exchange import Lost, Wire
from abr.health import AgentMonitor

HOST = "agent.east.example"
CARD = json.dumps({"name": "agent-east"}).encode()


class Watched:
    """A monitor at work, and what it said."""

    agent = None

    def __init__(self, certificates):
        self.transport = transport(certificates, EAST)
        self.wire = Wire(self.transport)
        self.said = []
        self.probes = []  # when something was said, how many there had been
        self.monitor = AgentMonitor(
            f"https://{HOST}/",
            self.wire,
            lambda why: self.say("up", self.monitor.card),
            lambda why: self.say("down", why),
        )

    def say(self, what, details):
        self.said.append((what, self.monitor.up, details))
        self.probes.append(len(self.agent.asked) if self.agent else None)

    async def __aenter__(self):
        self.task = asyncio.create_task(self.monitor.run())
        return self

    async def __aexit__(self, *error):
        self.task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await self.task
        await self.transport.aclose()


class Agent(Hop):
    """An agent that answers its probes with the next one of these, and then with the last."""

    def __init__(self, certificates, *answers):
        super().__init__(certificates, EAST, says(*answers), port=9443, name=HOST)

    async def probed(self, times):
        """This many times more, and the last answer has arrived."""
        goal = len(self.asked) + times + 1
        await until(lambda: len(self.asked) >= goal)


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(health, "EVERY", 0.02)
    monkeypatch.setattr(health, "TIMEOUT", 0.5)


@pytest.fixture
def watched(certificates):
    return Watched(certificates)


GOOD, BAD = http(CARD), http(b"", 503)


def test_the_values_of_section_3_12(monkeypatch):
    monkeypatch.undo()
    assert (health.EVERY, health.TIMEOUT, health.FAILURES, health.SUCCESSES) == (1, 1, 3, 3)


async def test_one_good_probe_is_enough_at_the_start(certificates, watched):
    async with Agent(certificates, GOOD) as agent, watched:
        await agent.probed(5)
    assert watched.said == [("up", True, CARD)]  # and nothing more for the same card
    [asked] = {(asked.method, asked.path) for asked in agent.asked}
    assert asked == ("GET", "/.well-known/agent-card.json")


async def test_an_agent_that_comes_later(certificates, watched):
    async with watched:
        await asyncio.sleep(0.2)
        assert watched.said == []  # it was never up, so it did not go down
        async with Agent(certificates, GOOD):
            await until(lambda: watched.said)
    assert watched.said == [("up", True, CARD)]


async def test_two_bad_probes_are_no_reason(certificates, watched):
    async with Agent(certificates, GOOD, BAD, BAD, GOOD, BAD, BAD, GOOD) as agent, watched:
        await agent.probed(8)
    assert [what for what, *_ in watched.said] == ["up"]


async def test_three_bad_probes_and_then_three_good_ones(certificates, watched):
    answers = [GOOD, BAD, BAD, BAD, BAD, GOOD, GOOD, BAD, GOOD, GOOD]
    async with Agent(certificates, *answers, GOOD) as watched.agent, watched:
        await until(lambda: len(watched.said) == 3)
    assert watched.said[1:] == [("down", False, "HTTP 503"), ("up", True, CARD)]
    assert watched.probes == [1, 4, 11]  # the bad one in between starts the count again


async def test_a_new_card(certificates, watched):
    new = b'{"name": "agent-east", "version": "2"}'
    async with Agent(certificates, GOOD, GOOD, http(new)) as agent, watched:
        await agent.probed(5)
    assert watched.said == [("up", True, CARD), ("up", True, new)]


@pytest.mark.parametrize(
    "answer",
    [
        http(CARD, 201),
        http(b"", 302, location="https://evil.example/"),
        http(b""),
        http(b"[]"),
        http(b"{"),
        http(b"[" * 100_000),
        http(b'{"a": "' + bytes(1024 * 1024).replace(b"\0", b"x") + b'"}'),
        b"nonsense\r\n\r\n",
    ],
    ids=["201", "redirect", "nothing", "list", "half", "deep", "big", "no http"],
)
async def test_what_is_no_card(certificates, watched, answer):
    async with Agent(certificates, answer) as agent, watched:
        await agent.probed(4)
        assert not watched.task.done()
    assert watched.said == []


async def test_an_agent_with_the_certificate_of_another_one(certificates, watched):
    agent = Hop(certificates, EAST, says(GOOD), port=9443, name="agent.west.example")
    async with agent, watched:
        await asyncio.sleep(0.2)
    assert (agent.asked, watched.said) == ([], [])


async def test_a_frozen_agent(certificates, watched, monkeypatch):
    """It still takes connections, but it answers nothing any more."""
    monkeypatch.setattr(health, "TIMEOUT", 0.05)
    frozen = asyncio.Event()

    async def answer(asked, writer):
        if frozen.is_set():
            await asyncio.sleep(3600)
        writer.write(GOOD)

    async with Hop(certificates, EAST, answer, port=9443, name=HOST), watched:
        await until(lambda: watched.said)
        frozen.set()
        await until(lambda: len(watched.said) == 2)
    assert watched.said[1] == ("down", False, "no answer within 0.05 s")


async def test_a_refused_connection_during_a_request_counts_at_once(certificates, watched):
    async with Agent(certificates, GOOD) as watched.agent, watched:
        await watched.agent.probed(2)
        watched.monitor.failed_now("ConnectError: refused")
        watched.monitor.failed_now("ConnectError: refused")
        assert watched.said[1:] == [("down", False, "ConnectError: refused")]
        await until(lambda: len(watched.said) == 3)
    assert watched.said[2] == ("up", True, CARD)
    assert watched.probes[2] - watched.probes[1] in (2, 3)  # one may have been on its way


async def test_requests_that_wait_for_it_end_when_it_is_down(certificates, watched):
    async def answer(asked, writer):
        if asked.method == "POST":
            await asyncio.sleep(3600)
        writer.write(GOOD)

    async with Hop(certificates, EAST, answer, port=9443, name=HOST) as agent, watched:
        await until(lambda: watched.said)
        waiting = asyncio.create_task(watched.wire.send("POST", f"https://{HOST}/", []))
        await until(lambda: any(asked.method == "POST" for asked in agent.asked))
        watched.monitor.failed_now("x")
        with pytest.raises(Lost, match="declared down"):
            await asyncio.wait_for(waiting, 0.5)


async def test_a_slow_answer_does_not_delay_the_next_probe(certificates, watched, monkeypatch):
    monkeypatch.setattr(health, "EVERY", 0.1)

    async def answer(asked, writer):
        await asyncio.sleep(0.08)
        writer.write(GOOD)

    async with Hop(certificates, EAST, answer, port=9443, name=HOST) as agent, watched:
        await asyncio.sleep(1.05)
    assert 8 <= len(agent.asked) <= 12  # 6 if it waited after each answer
