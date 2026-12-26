"""Whole gateways, each from one file (Phase 6, step 9)."""

import asyncio
import json
import signal
import socket
import subprocess

import httpx
import pytest
import yaml
from lab import ABR, APPLY, DIAG, Lab, host, lan
from sessions import EAST, HUB, NOC, PORT, address, until
from stage import error_of, message, rpc

from abr.config import SESSION_PORT
from abr.core.checks import Mode
from abr.dataplane.errors import Code
from abr.gateway import Gateway
from abr.session.fsm import State


@pytest.fixture
def lab(tmp_path, certificates):
    return Lab(tmp_path, certificates, HUB, EAST, NOC)


def ask(client, text="hello", name=APPLY, **ids):
    return client.post(f"/cap/{name}", content=rpc("SendMessage", message(text, **ids)))


async def test_a_request_from_one_domain_to_another(lab):
    async with lab, lab.client() as client:
        answer = (await ask(client)).json()["result"]["task"]
        assert answer["artifacts"][0]["parts"] == [{"text": "done by agent-east"}]
        assert (await client.get("/catalog")).json()["capabilities"] == [
            {"name": APPLY, "safe": False},
            {"name": DIAG, "safe": True},
            {"name": "secops.example/ioc.lookup", "safe": True},
        ]
        assert [line["capability"] for line in lab.executions(EAST)] == [APPLY]
        [started] = lab.events(NOC, "started")
        assert len(bytes.fromhex(started["boot_id"])) == 8
        [up] = lab.events(EAST, "agent_up")
        assert (up["agent"], up["why"]) == ("agent-east", "answers")
    sessions = lab.events(NOC, "session_down")
    assert {event["neighbor"] for event in sessions} == {EAST, HUB}  # they said goodbye


async def test_the_card_leads_back_to_our_own_gateway(lab):
    async with lab, lab.client() as client:
        card = (await client.get(f"/cap/{APPLY}/.well-known/agent-card.json")).json()
        [interface] = card["supportedInterfaces"]
        assert interface["url"] == f"https://gw.{NOC}:8443/cap/{APPLY}"
        assert card["name"] == "agent-east"


async def test_an_agent_that_stops_and_comes_back(lab):
    async with lab:
        await lab.stop(EAST, "agent")
        await until(lambda: lab.path(NOC) is None)
        assert [event["agent"] for event in lab.events(EAST, "agent_down")] == ["agent-east"]
        lab.start(EAST, "agent")
        await until(lambda: lab.path(NOC) == [EAST], limit=10)
        assert len(lab.events(EAST, "agent_up")) == 2


async def test_a_dead_agent_is_noticed_by_the_first_request(lab):
    """Nobody has to wait for three failed probes."""
    async with lab, lab.client() as client:
        await lab.stop(EAST, "agent")
        response = await ask(client)
        assert error_of(response) in (Code.NO_ROUTE, Code.NEXT_HOP_UNREACHABLE)
        assert len(lab.events(EAST, "agent_down")) == 1
        assert lab.executions(EAST) == []


async def test_a_request_ends_when_the_session_to_its_gateway_ends(lab):
    async with lab, lab.client() as client:
        asking = asyncio.create_task(ask(client, "work=1"))
        await until(lambda: lab.executions(EAST))
        lab.gateway(NOC).sessions.shut(EAST)
        assert error_of(await asyncio.wait_for(asking, 0.5)) == Code.OUTCOME_UNKNOWN


async def test_a_gateway_that_stops_answers_first(lab):
    async with lab, lab.client() as client:
        asking = asyncio.create_task(ask(client, "work=0.5"))
        await until(lambda: lab.executions(EAST))
        await lab.stop(EAST)
        task = (await asking).json()["result"]["task"]
        assert task["status"]["state"] == "TASK_STATE_COMPLETED"


async def test_what_it_gets_from_its_file(tmp_path, certificates, monkeypatch):
    monkeypatch.setenv("ABR_LAB", "1")
    lab = Lab(tmp_path, certificates, EAST, NOC)
    lab.change(
        EAST,
        hold_time=9,
        route_lifetime=30,
        lab={"mode": "origin", "leak_check": False, "tls_key_log": str(tmp_path / "keys")},
    )
    lab.change(NOC, hold_time=6)
    async with lab, lab.client() as client:
        await ask(client)
        config = lab.gateway(EAST).core.config
        assert (config.mode, config.leak_check, config.lifetime) == (Mode.ORIGIN, False, 30)
        [up] = lab.events(EAST, "session_up")
        assert up["hold"] == 6  # the lower offer
    keys = (tmp_path / "keys").read_text()
    # A session, a request from outside and one to the agent
    assert keys.count("CLIENT_TRAFFIC_SECRET_0") >= 3


async def test_a_lan_side_for_clients_without_a_certificate(tmp_path, certificates, monkeypatch):
    monkeypatch.setenv("ABR_LAB", "1")
    lab = Lab(tmp_path, certificates, EAST, NOC)
    lab.change(NOC, lab={"plain_lan": True})
    ours, theirs = f"http://{lan(NOC)}:8443", f"http://{address(NOC)}:8443"
    async with lab, httpx.AsyncClient(trust_env=False, headers={"A2A-Version": "1.0"}) as client:
        card = (await client.get(f"{ours}/cap/{APPLY}/.well-known/agent-card.json")).json()
        [url] = [interface["url"] for interface in card["supportedInterfaces"]]
        assert url == f"{ours}/cap/{APPLY}"
        answer = await client.post(url, content=rpc("SendMessage", message()))
        assert answer.json()["result"]["task"]["status"]["state"] == "TASK_STATE_COMPLETED"
        with pytest.raises(httpx.TransportError):  # the side of the neighbors is as always
            await client.post(f"{theirs}/fwd/{APPLY}", content=rpc("SendMessage", message()))
        async with lab.admin(NOC) as admin:  # nothing that `abr lab heal` could undo
            assert (await admin.get("/summary")).json()["lab"] == {}


async def test_too_many_routes_from_one_neighbor(tmp_path, certificates):
    lab = Lab(tmp_path, certificates, HUB, NOC)
    [hub] = yaml.safe_load(lab.file(NOC).read_text())["neighbors"]
    lab.change(NOC, neighbors=[hub | {"max_routes": 1}])
    for domain, kind in (HUB, "agent"), (HUB, "gateway"), (NOC, "gateway"):
        lab.start(domain, kind)
    await until(lambda: lab.events(NOC, "session_down"))
    assert "routes" in lab.events(NOC, "session_down")[0]["why"]
    for domain, kind in (HUB, "agent"), (HUB, "gateway"), (NOC, "gateway"):
        await lab.stop(domain, kind)


async def test_a_gateway_that_comes_back(lab):
    async with lab:
        await lab.stop(EAST)
        await until(lambda: lab.path(NOC) is None)
        lab.start(EAST)
        await until(lambda: lab.path(NOC) == [EAST])
        assert len(lab.events(EAST, "started")) == 2  # its log goes on


def connections():
    """(from, to, port) of every open TCP connection on this machine."""
    with open("/proc/net/tcp") as table:
        rows = [line.split() for line in table][1:]
    ends = [[part.split(":") for part in row[1:3]] for row in rows if row[3] == "01"]
    return {
        (*(socket.inet_ntoa(bytes.fromhex(ip)[::-1]) for ip, _ in both), int(both[1][1], 16))
        for both in ends
    }


async def test_where_its_connections_start(lab):
    """On the WAN side always at our own address there, so a neighbor sees who it is."""
    async with lab, lab.client() as client:
        await ask(client)
        assert (address(NOC), address(EAST), 8443) in connections()
        assert ("127.0.0.1", host(EAST), 9443) in connections()  # the agent is on the other side


async def test_the_start_limit_is_the_one_in_the_file(lab):
    lab.change(NOC, request_start_limit=0.001)
    async with lab, lab.client() as client:
        assert error_of(await ask(client)) == Code.TOO_LATE
        assert lab.executions(EAST) == []


async def test_one_part_that_fails_ends_the_whole_gateway(lab, monkeypatch):
    gateway = Gateway(lab.file(EAST))
    monkeypatch.setattr(gateway.core, "tick", lambda: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        await asyncio.wait_for(gateway.run(), 2)
    lab.start(EAST)  # the ports are free again
    await lab.stop(EAST)


def run(*command):
    return subprocess.run([ABR, *map(str, command)], capture_output=True, text=True, timeout=20)


async def process(kind, file):
    pipe = asyncio.subprocess.PIPE
    return await asyncio.create_subprocess_exec(
        ABR, kind, "--config", str(file), stdout=pipe, stderr=pipe
    )


async def test_a_gateway_as_a_process(lab):
    """Started and ended as in the lab. Its event log goes to standard output."""
    lab.change(EAST, event_log=None)
    async with lab:
        assert lab.gateway(NOC).sessions.state(EAST) is State.ESTABLISHED
        await lab.stop(EAST)
        east = await process("gateway", lab.file(EAST))
        first = json.loads(await asyncio.wait_for(east.stdout.readline(), 5))
        assert (first["ev"], first["domain"]) == ("started", EAST)
        await until(lambda: lab.path(NOC) == [EAST])
        async with lab.client() as client:
            assert "done by agent-east" in (await ask(client)).text
        east.send_signal(signal.SIGTERM)
        assert await asyncio.wait_for(east.wait(), 5) == 0
        rest = [json.loads(line) for line in (await east.stdout.read()).splitlines()]
        assert {"agent_up", "session_up", "session_down"} <= {event["ev"] for event in rest}
        assert await east.stderr.read() == b""
        await until(lambda: lab.path(NOC) is None)


async def test_an_agent_as_a_process(lab):
    agent = await process("agent", lab.file(EAST, "agent"))
    lab.start(EAST)
    await until(lambda: lab.events(EAST, "agent_up"))
    agent.send_signal(signal.SIGINT)  # Ctrl+C
    assert await asyncio.wait_for(agent.wait(), 5) == 0
    assert (await agent.stdout.read(), await agent.stderr.read()) == (b"", b"")
    await lab.stop(EAST)


def test_mistakes_end_in_one_line(lab):
    done = run("gateway", "--config", "/nowhere.yaml")
    assert (done.returncode, done.stdout) == (1, "")
    assert done.stderr == "error: [Errno 2] No such file or directory: '/nowhere.yaml'\n"
    (lab.folder / "domains.yaml").write_text("east.example: [abc]")
    done = run("gateway", "--config", lab.file(EAST))
    assert (done.returncode, done.stderr.count("\n")) == (1, 1)
    assert f"error: {lab.folder}/domains.yaml: " in done.stderr
    done = run("agent", "--config", lab.file(EAST))  # the wrong kind of file
    assert done.returncode == 1
    assert done.stderr.startswith(f"error: {lab.file(EAST)}:\n  name: Field required\n")


def test_the_wrong_key_for_a_certificate(lab):
    other = lab.certificates / "ca" / NOC
    lab.change(EAST, tls=lab._tls(EAST) | {"key": other / "key.pem"})
    with pytest.raises(ValueError, match=f"{EAST}/cert.pem, its key or its CA: .*MISMATCH"):
        Gateway(lab.file(EAST))


@pytest.mark.parametrize("place", [(address, 8443), (lan, 8443), (address, PORT)])
def test_a_port_that_is_taken(lab, place):
    side, port = place
    with socket.create_server((side(EAST), port)):
        done = run("gateway", "--config", lab.file(EAST))
    assert (done.returncode, done.stderr.count("\n")) == (1, 1)
    assert "ddress already in use" in done.stderr


def test_a_failed_start_leaves_no_port_open(lab):
    with socket.create_server((lan(EAST), 8443)), pytest.raises(OSError, match="in use"):
        Gateway(lab.file(EAST))
    socket.create_server((address(EAST), 8443)).close()


def test_the_tests_use_the_real_port():
    assert SESSION_PORT == PORT
