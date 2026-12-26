"""What the network operator types: abr noc send and abr noc ask (Sections 3.20 and 4.12)."""

import asyncio
import re
import time
import uuid

import pytest
from lab import APPLY, DIAG, LOOKUP, Lab
from sessions import EAST, HUB, NOC, until

from abr.names import Capability
from abr.noc.client import NocClient, OutcomeUnknown, to_gateway

CONTEXT = r"context:      [0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[0-9a-f]{4}-[0-9a-f]{12}\n"


@pytest.fixture
async def lab(tmp_path, certificates):
    async with Lab(tmp_path, certificates, HUB, EAST, NOC) as lab:
        yield lab


def noc(lab, *argv):
    return lab.abr(NOC, "noc", *argv, "--config", lab.file(NOC, "client"))


def long_ago():
    """A context id from a minute ago, so nobody has to wait before the question."""
    ms = int((time.time() - 60) * 1000)
    return str(uuid.UUID(int=ms << 80 | 7 << 76 | 0b10 << 62 | uuid.uuid4().int % 2**62))


async def test_send(lab):
    code, out, err = await noc(lab, "send", APPLY, "add a VLAN")
    assert (code, err) == (0, "")
    answer = "state:        completed\nanswer:       done by agent-east\n"
    assert re.fullmatch(CONTEXT + answer, out)


async def test_an_agent_that_asks_back(lab):
    code, out, _ = await noc(lab, "send", DIAG, "need approval")
    assert (code, out.splitlines()[1:]) == (
        0,
        ["state:        input required", "answer:       Shall I do it?"],
    )


async def test_nothing_was_done(lab):
    code, out, err = await noc(lab, "send", "netops.example/nothing", "x")
    assert (code, err.count("\n")) == (1, 1)
    assert err.endswith('(HTTP 404): {"error":"NO_ROUTE","gateway":"noc.example"}\n')
    assert re.fullmatch(CONTEXT, out)


async def test_the_outcome_is_unknown_and_asking_finds_it(lab):
    """The session to east ends while its agent works. The way back to it leads over hub."""
    sending = asyncio.create_task(noc(lab, "send", APPLY, "work=1"))
    await until(lambda: lab.executions(EAST))
    await lab.abr(NOC, "neighbor", "shut", EAST)
    code, out, err = await sending
    context = out.split()[1]
    assert code == 3
    assert err == (
        "error: JSON-RPC Error -31503: OUTCOME_UNKNOWN: the request was sent and no answer came, "
        f"check before sending it again\nask with: abr noc ask {APPLY} {context}\n"
    )
    await until(lambda: lab.path(NOC) == [HUB, EAST])
    code, out, err = await noc(lab, "ask", APPLY, context)
    assert (code, out) == (0, "state:        completed\nanswer:       done by agent-east\n")
    assert re.fullmatch(r"waiting 1[0-5] s, until no gateway can start it any more\n", err)
    assert len(lab.executions(EAST)) == 1


async def test_ask_without_waiting(lab):
    context = long_ago()
    async with to_gateway(lab.file(NOC, "client")) as http:
        await NocClient(http).send(Capability.parse(LOOKUP), "is it bad", context)
    done = "state:        completed\nanswer:       done by agent-hub\n"
    assert await noc(lab, "ask", LOOKUP, context) == (0, done, "")


async def test_ask_for_something_that_was_never_done(lab):
    answer = await noc(lab, "ask", LOOKUP, long_ago())
    assert answer == (0, "never done, sending it again is safe\n", "")


async def test_ask_while_nobody_can_say(lab):
    context, name = long_ago(), Capability.parse(APPLY)
    async with to_gateway(lab.file(NOC, "client")) as http:
        sending = asyncio.create_task(NocClient(http).send(name, "work=1", context))
        await until(lambda: lab.executions(EAST))
        for domain in EAST, HUB:
            await lab.abr(NOC, "neighbor", "shut", domain)
        with pytest.raises(OutcomeUnknown):
            await sending
    code, out, err = await noc(lab, "ask", APPLY, context)
    assert (code, out) == (3, "")
    assert err.startswith("error: ")
    assert err.endswith("\nstill unknown, ask again later\n")


async def test_no_gateway(lab):
    await lab.stop(NOC)
    code, out, err = await noc(lab, "send", APPLY, "x")
    assert (code, err.count("\n")) == (1, 1)
    assert "communication error" in err


async def test_wrong_input(lab):
    code, _, err = await noc(lab, "send", "nonsense", "x")
    assert (code, err) == (1, "error: not a capability: 'nonsense'\n")
    lab.file(NOC, "client").write_text("gateway: gw.noc.example\n")
    code, _, err = await noc(lab, "send", APPLY, "x")
    assert (code, "tls: Field required" in err) == (1, True)
