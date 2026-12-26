"""The HTTPS listener as clients see it: real TLS, and who the client is."""

import asyncio
import signal
import socket
import time
import tracemalloc

import httpx
import pytest
from hops import says
from network import EAST
from sessions import context, until
from stage import APPLY, Stage, done, error_of, message, rpc

from abr import transport
from abr.dataplane import listeners
from abr.dataplane.errors import Code
from abr.pki import client_context

URL = f"/cap/{APPLY}"


@pytest.fixture
async def stage(certificates, tmp_path):
    stage = Stage(certificates, tmp_path)
    yield stage
    await stage.transport.aclose()


async def test_the_certificate_says_who_the_client_is(stage):
    async with stage.hop(EAST, says(done())):
        async with stage.listening("noc-ops") as ops:
            response = await ops.post(URL, content=rpc("SendMessage", message()))
            assert "result" in response.json()
            assert "server" not in response.headers
            response = await ops.post(URL, content=rpc("GetTask", {"id": "t-1"}))
            assert "result" in response.json()
        async with stage.listening("noc-guest") as guest:
            response = await guest.post(URL, content=rpc("GetTask", {"id": "t-1"}))
            assert error_of(response) == Code.TASK_NOT_FOUND


async def test_answers_do_not_wait_for_an_acknowledgement(stage):
    """Headers and body are two writes. Without this option the second one waits up to 40 ms until
    the client has acknowledged the first one, and that at every gateway of the way."""
    async with stage.listening() as client:
        await client.get("/catalog")
        [connection] = client.listener.server_state.connections
        sock = connection.transport.get_extra_info("socket")
        assert sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY)


async def test_a_certificate_of_another_ca(stage):
    async with stage.listening(ca="other") as client:
        with pytest.raises(httpx.TransportError):
            await client.get("/catalog")


async def test_a_body_of_one_octet_too_many_gets_its_answer(stage):
    room = 1024 * 1024 - len(rpc("SendMessage", message("")))
    async with stage.hop(EAST, says(done())) as east, stage.listening() as client:
        for more, status in ((0, 200), (1, 413)):
            body = rpc("SendMessage", message("x" * (room + more)))
            assert (await client.post(URL, content=body)).status_code == status
    assert len(east.asked) == 1


@pytest.mark.parametrize("then", ["keep-alive", "close"])
async def test_a_client_that_sends_everything_before_it_listens(stage, certificates, then):
    """If we stopped reading, it would find a broken connection and never see the 413."""

    def ask(place):
        tls = context(client_context, certificates, "noc-ops.noc.example", "http/1.1")
        with (
            socket.create_connection(place) as sock,
            tls.wrap_socket(sock, server_hostname="gw.noc.example") as connection,
        ):
            size = 30 * 1024 * 1024
            head = f"POST {URL} HTTP/1.1\r\nhost: x\r\nconnection: {then}\r\n"
            connection.sendall(f"{head}content-length: {size}\r\n\r\n".encode() + bytes(size))
            return connection.recv(1000)

    async with stage.listening() as client:
        answer = await asyncio.to_thread(ask, client.place)
    assert answer.startswith(b"HTTP/1.1 413")


async def test_a_client_that_hangs_up_while_it_sends(stage, certificates, caplog):
    """That is no mistake of ours, so there is no traceback, or anybody could fill our log."""
    tls = context(client_context, certificates, "noc-ops.noc.example", "http/1.1")
    head = f"POST {URL} HTTP/1.1\r\nhost: x\r\ncontent-length: 100\r\n\r\n"
    async with stage.hop(EAST, says(done())) as east, stage.listening() as client:
        name = "gw.noc.example"
        _, writer = await asyncio.open_connection(*client.place, ssl=tls, server_hostname=name)
        writer.write(f"{head}not even half".encode())
        state = client.listener.server_state
        await until(lambda: state.tasks)
        writer.close()
        await until(lambda: not (state.tasks or state.connections))
    assert (east.asked, [one.getMessage() for one in caplog.records]) == ([], [])


def test_the_client_gives_up_an_idle_connection_first():
    """Watch out 3 of Phase 6: a request must not go into a connection that is being closed."""
    server = listeners.Listener(None).config.timeout_keep_alive
    assert (transport.KEEP, server) == (20, 75)


async def test_a_body_without_an_end_does_not_fill_the_memory(stage):
    piece = bytes(1024 * 1024)
    left = iter([{"type": "http.request", "body": piece, "more_body": n < 99} for n in range(100)])

    async def receive():
        return next(left)

    async def send(event):
        sent.append(event)

    sent = []
    scope = {"type": "http", "method": "POST", "path": URL, "headers": [], "query_string": b""}
    tracemalloc.start()
    await listeners.lan_app(stage.forwarder)(scope, receive, send)
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert sent[0]["status"] == 413
    assert peak < 10 * len(piece)


async def test_signals_are_for_the_gateway(stage):
    before = signal.getsignal(signal.SIGTERM)
    async with stage.listening() as client:
        await client.get("/catalog")
        assert signal.getsignal(signal.SIGTERM) is before


async def test_a_request_that_never_ends_does_not_keep_the_gateway_from_stopping(
    stage, monkeypatch
):
    monkeypatch.setattr(listeners, "GRACE", 0.2)

    async def silent(asked, writer):
        client.listener.should_exit = True
        await asyncio.sleep(3600)

    async with stage.hop(EAST, silent), stage.listening() as client:
        asking = client.post(URL, content=rpc("SendMessage", message()))
        response = await asyncio.wait_for(asking, 2)
    assert response.status_code == 500  # no JSON-RPC, so the outcome is unknown


async def test_nobody_waits_for_idle_connections_when_the_gateway_stops(stage):
    """A client does not look at them, so it would not say goodbye before it needs one again."""
    async with stage.listening() as client:
        assert (await client.get("/catalog")).status_code == 200
        client.listener.should_exit = True
        started = time.monotonic()
        await until(lambda: not client.listener.server_state.connections)
        assert time.monotonic() - started < 1


async def test_a_request_may_finish_when_the_gateway_stops(stage):
    async def slow(asked, writer):
        client.listener.should_exit = True
        await asyncio.sleep(0.3)
        writer.write(done())

    async with stage.hop(EAST, slow), stage.listening() as client:
        response = await client.post(URL, content=rpc("SendMessage", message()))
    assert "result" in response.json()
