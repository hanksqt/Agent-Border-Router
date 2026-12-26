import asyncio
import gc
import random
import socket
import weakref
from collections import Counter

import pytest
from hops import STREAM, STREAM_END, Hop, chunk, http, says, transport
from sessions import EAST, NOC, WEST, address, context, until

from abr.dataplane import exchange as module
from abr.dataplane.exchange import Lost, NotSent, TooLate, Wire
from abr.pki import server_context

HOST = "gw.east.example"
URL = f"https://{HOST}:8443/fwd/netops.example/change"
EVENTS = [
    b"data: 1\r\n\r\n",
    b": ping\n\n",
    b"event: x\rdata: 2\r\r",
    b"data: 3\r\n\n",
    b"event: x\r\ndata: 4\r\n\r\n",
    b"\n\r\n",
]


@pytest.fixture
async def connect(certificates):
    """What gw-noc uses to reach others. Closes every connection at the end."""
    made = []

    def make(names, **options):
        made.append(transport(certificates, NOC, names, **options))
        return made[-1]

    yield make
    for one in made:
        await one.aclose()


@pytest.fixture
def wire(connect):
    return Wire(connect({HOST: EAST, "gw.west.example": EAST}))


async def silent(asked, writer):
    await asyncio.sleep(3600)


def begins(*parts, then=silent):
    async def answer(asked, writer):
        for part in parts:
            writer.write(part)
        await writer.drain()
        await then(asked, writer)

    return answer


async def hangs_up(asked, writer):
    writer.close()


async def collect(exchange):
    found = []
    try:
        async for event in exchange.events():
            found.append(event)
    except Lost:
        found.append(Lost)
    return found


async def test_the_next_hop_gets_these_headers_and_no_others(certificates, wire):
    async with Hop(certificates, EAST, says(http({"id": 1}, 418, abrp_served_by=EAST))) as east:
        exchange = await wire.send("POST", URL, {"accept": "a/b"}, b"body")
        assert (exchange.status, exchange.headers["abrp-served-by"]) == (418, EAST)
        assert await exchange.read() == b'{"id": 1}'
    [asked] = east.asked
    assert (asked.method, asked.path, asked.body) == ("POST", "/fwd/netops.example/change", b"body")
    assert asked.headers == {"host": f"{HOST}:8443", "accept": "a/b", "content-length": "4"}
    assert east.connections == [address(NOC)]  # our own address, so a link can be cut by address


async def test_connections_are_used_again_but_only_for_the_same_name(certificates, wire):
    async with Hop(certificates, EAST, says(http())) as east:
        for _ in range(3):
            await (await wire.send("GET", URL, {})).read()
        assert len(east.connections) == 1
        # gw.west.example is said to be at the same address, but the certificate there is of east
        with pytest.raises(NotSent, match=r"gw\.west\.example"):
            await wire.send("GET", URL.replace(HOST, "gw.west.example"), {})
        assert len(east.asked) == 3


async def test_nobody_listens(wire):
    with pytest.raises(NotSent):
        await wire.send("POST", URL, {}, b"body")


async def test_an_idle_connection_is_given_up_before_the_server_does_it(
    certificates, wire, monkeypatch
):
    monkeypatch.setattr("abr.transport.KEEP", 0.05)
    async with Hop(certificates, EAST, says(http())) as east:
        for wait in (0, 0.1):
            await asyncio.sleep(wait)
            await (await wire.send("GET", URL, {})).read()
        assert len(east.connections) == 2


async def test_a_name_without_an_address(wire):
    with pytest.raises(NotSent, match="no address"):
        await wire.send("POST", "https://gw.rogue.example:8443/", {}, b"body")


async def test_a_handshake_that_never_ends(wire, monkeypatch):
    monkeypatch.setattr(module, "CONNECT", 0.1)
    with (
        socket.create_server((address(EAST), 8443)),
        pytest.raises(NotSent, match="TimeoutError"),
    ):
        await wire.send("POST", URL, {}, b"body")


async def test_a_server_of_another_ca(certificates, wire):
    async with Hop(certificates, EAST, says(http()), ca="other") as east:
        with pytest.raises(NotSent, match="CERTIFICATE_VERIFY_FAILED"):
            await wire.send("POST", URL, {}, b"body")
        assert east.asked == []


async def test_a_server_that_does_not_know_our_ca(certificates, connect):
    """In TLS 1.3 the client learns this only after it has sent its request."""
    stranger = Wire(connect({HOST: EAST}, ca="other"))
    async with Hop(certificates, EAST, says(http())) as east:
        with pytest.raises(Lost):
            await stranger.send("POST", URL, {}, b"body")
        assert east.asked == []


async def test_no_answer_for_a_long_time(certificates, wire, monkeypatch):
    monkeypatch.setattr(module, "READ", 0.1)
    async with Hop(certificates, EAST, silent) as east:
        with pytest.raises(Lost, match="ReadTimeout"):
            await wire.send("POST", URL, {}, b"body")
        assert len(east.asked) == 1


async def test_the_limit_for_connecting_does_not_cut_off_the_work(certificates, wire, monkeypatch):
    async def slow(asked, writer):
        await asyncio.sleep(0.3)
        writer.write(http(b"done"))

    monkeypatch.setattr(module, "CONNECT", 0.15)
    async with Hop(certificates, EAST, slow):
        assert await (await wire.send("POST", URL, {}, b"body")).read() == b"done"


async def test_a_target_that_does_not_read(certificates, wire, monkeypatch):
    async def connected(reader, writer):
        await asyncio.sleep(3600)

    monkeypatch.setattr(module, "WRITE", 0.1)
    tls = context(server_context, certificates, EAST, "http/1.1")
    server = await asyncio.start_server(connected, address(EAST), 8443, ssl=tls)
    with pytest.raises(Lost, match="WriteTimeout"):
        await wire.send("POST", URL, {}, b"x" * 30_000_000)
    server.close()
    server.abort_clients()


@pytest.mark.parametrize("then", [silent, hangs_up])
@pytest.mark.parametrize("part", [b"", b"HTTP/1.1 200 OK\r\ncontent-le", http(b"0123456789")[:-1]])
async def test_an_answer_that_never_becomes_whole(certificates, wire, monkeypatch, part, then):
    monkeypatch.setattr(module, "READ", 0.1)
    async with Hop(certificates, EAST, begins(part, then=then)):
        with pytest.raises(Lost):
            await (await wire.send("POST", URL, {}, b"body")).read()


@pytest.mark.parametrize("answer", [b"SSH-2.0-OpenSSH_10\r\n\r\n", b"\0" * 200_000])
async def test_something_that_is_not_http(certificates, wire, answer):
    async with Hop(certificates, EAST, says(answer)):
        with pytest.raises(Lost):
            await (await wire.send("POST", URL, {}, b"body")).read()


async def test_an_answer_can_have_10_mib_and_not_one_octet_more(certificates, wire):
    whole = b"x" * 10 * 1024 * 1024
    async with Hop(certificates, EAST, says(http(whole), http(whole + b"x"))):
        assert await (await wire.send("GET", URL, {})).read() == whole
        with pytest.raises(Lost, match="10 MiB"):
            await (await wire.send("GET", URL, {})).read()


async def test_after_the_start_limit_nothing_is_sent(certificates, connect):
    now = 1000.0
    wire = Wire(connect({HOST: EAST}), clock=lambda: now)
    async with Hop(certificates, EAST, says(http())) as east:
        await (await wire.send("POST", URL, {}, b"1", start_by=1_000_000)).read()
        for limit in (999_999, 0):  # over the open connection, then over a new one
            with pytest.raises(TooLate):
                await wire.send("POST", URL, {}, b"2", start_by=limit)
        await (await wire.send("POST", URL, {}, b"3")).read()
        assert [asked.body for asked in east.asked] == [b"1", b"3"]


async def test_the_clock_is_read_after_the_handshake(certificates, connect):
    """A handshake can take a second, and the time can run out in it."""
    times = iter([1000.002])
    wire = Wire(connect({HOST: EAST}), clock=lambda: next(times))
    async with Hop(certificates, EAST, says(http())) as east:
        with pytest.raises(TooLate):
            await wire.send("POST", URL, {}, b"body", start_by=1_000_001)
        await until(lambda: len(east.connections) == 1)


async def test_the_target_is_declared_down_before_anything_was_sent(wire):
    with socket.create_server((address(EAST), 8443)):
        waiting = asyncio.create_task(wire.send("POST", URL, {}, b"body"))
        await asyncio.sleep(0.05)
        wire.gone("gw.west.example")
        await asyncio.sleep(0.05)
        assert not waiting.done()
        for _ in range(4):  # more than one can say so
            wire.gone(HOST)
            await asyncio.sleep(0)
        with pytest.raises(NotSent, match="declared down"):
            await asyncio.wait_for(waiting, 0.1)


async def test_the_target_is_declared_down_before_its_answer(certificates, wire):
    async with Hop(certificates, EAST, silent) as east:
        waiting = asyncio.create_task(wire.send("POST", URL, {}, b"body"))
        await until(lambda: east.asked)
        wire.gone(HOST)
        with pytest.raises(Lost, match="declared down"):
            await asyncio.wait_for(waiting, 0.1)


async def test_the_target_is_declared_down_in_the_middle_of_its_answer(certificates, wire):
    async with Hop(certificates, EAST, begins(http(b"0123456789")[:-1])):
        exchange = await wire.send("POST", URL, {}, b"body")
        wire.gone(HOST)  # nobody waits at this moment
        with pytest.raises(Lost, match="declared down"):
            await asyncio.wait_for(exchange.read(), 0.1)


async def test_who_comes_back_gets_new_requests(certificates, wire):
    async with Hop(certificates, EAST, says(http(b"back"))):
        wire.gone(HOST)
        assert await (await wire.send("GET", URL, {})).read() == b"back"


async def test_events_come_out_whole_wherever_the_stream_is_cut(certificates, wire):
    octets = [bytes([octet]) for octet in b"".join(EVENTS)]
    async with Hop(
        certificates,
        EAST,
        says(
            STREAM + b"".join(map(chunk, EVENTS)) + STREAM_END,
            STREAM + chunk(b"".join(EVENTS)) + STREAM_END,
            STREAM + b"".join(map(chunk, octets)) + STREAM_END,
        ),
    ):
        assert await collect(await wire.send("GET", URL, {})) == EVENTS
        assert await collect(await wire.send("GET", URL, {})) == EVENTS
        cut = await collect(await wire.send("GET", URL, {}))
        assert b"".join(cut) == b"".join(EVENTS)
        # A blank line can end in \r, and the \n behind it then comes with the next event
        assert [event.strip() for event in cut if event.strip()] == [
            event.strip() for event in EVENTS if event.strip()
        ]


async def test_the_end_of_a_stream_is_passed_on_as_it_is(certificates, wire):
    async with Hop(certificates, EAST, says(STREAM + chunk(b"data: 1\n\ndata: 2") + STREAM_END)):
        assert await collect(await wire.send("GET", URL, {})) == [b"data: 1\n\n", b"data: 2"]


@pytest.mark.parametrize("then", [silent, hangs_up])
async def test_a_stream_that_breaks_never_ends_inside_an_event(
    certificates, wire, monkeypatch, then
):
    monkeypatch.setattr(module, "READ", 0.1)
    parts = STREAM, chunk(b"data: 12345"), chunk(b"\n\n:\n\ndata: 2\n")
    async with Hop(certificates, EAST, begins(*parts, then=then)):
        found = await collect(await wire.send("GET", URL, {}))
        assert found == [b"data: 12345\n\n", b":\n\n", Lost]


async def test_the_target_is_declared_down_during_a_stream(certificates, wire):
    async with Hop(certificates, EAST, begins(STREAM, chunk(b"data: 1\n\n"))) as east:
        exchange = await wire.send("GET", URL, {})
        events = exchange.events()
        assert await anext(events) == b"data: 1\n\n"
        waiting = asyncio.ensure_future(anext(events))
        await asyncio.sleep(0.01)
        wire.gone(HOST)
        with pytest.raises(Lost, match="declared down"):
            await asyncio.wait_for(waiting, 0.1)
        assert len(east.asked) == 1


async def test_one_event_can_have_10_mib_and_a_stream_any_length(certificates, wire, monkeypatch):
    monkeypatch.setattr(module, "MAX_ANSWER", 100)
    event = b"data: " + b"x" * 92 + b"\n\n"
    async with Hop(
        certificates,
        EAST,
        says(
            STREAM + b"".join(map(chunk, [event] * 20)) + STREAM_END,
            STREAM + chunk(event) + chunk(b"data: " + b"x" * 95) + STREAM_END,
        ),
    ):
        assert await collect(await wire.send("GET", URL, {})) == [event] * 20
        assert await collect(await wire.send("GET", URL, {})) == [event, Lost]


async def test_whoever_stops_reading_closes_the_connection(certificates, wire):
    left = asyncio.Event()

    async def endless(asked, writer):
        writer.write(STREAM)
        while not writer.is_closing():
            writer.write(chunk(b"data: 1\n\n"))
            await asyncio.sleep(0.001)
        left.set()

    async with Hop(certificates, EAST, endless):
        exchange = await wire.send("GET", URL, {})
        assert await anext(exchange.events()) == b"data: 1\n\n"
        await exchange.close()
        await exchange.close()
        await asyncio.wait_for(left.wait(), 1)


async def test_a_finished_request_is_forgotten(certificates, wire):
    async with Hop(certificates, EAST, says(http())):
        exchange = await wire.send("GET", URL, {})
        await exchange.read()
        memory = weakref.ref(exchange)
        del exchange
        gc.collect()
        assert memory() is None


async def test_not_sent_is_never_a_lie(certificates, connect):
    """Whatever the moment in which the target is declared down or the caller is stopped."""
    rng = random.Random(6)
    ends = Counter()

    async def ask(wire, body):
        return await (await wire.send("POST", URL, {}, body)).read()

    async def one(number, east):
        wire = Wire(connect({HOST: EAST}))
        task = asyncio.create_task(ask(wire, str(number).encode()))
        await asyncio.sleep(rng.random() * 0.03)
        wire.gone(HOST)
        try:
            await task
        except (NotSent, Lost) as error:
            ends[type(error)] += 1
            await asyncio.sleep(0.01)
            seen = str(number).encode() in [asked.body for asked in east.asked]
            assert not (seen and isinstance(error, NotSent))
        else:
            ends["answered"] += 1

    async with Hop(certificates, EAST, says(http())) as east:
        for start in range(0, 400, 10):
            await asyncio.gather(*(one(number, east) for number in range(start, start + 10)))
    assert min(ends[NotSent], ends[Lost], ends["answered"]) > 0


async def test_no_request_waits_in_a_queue(certificates, wire, monkeypatch):
    """httpx has a limit of 100 connections unless told otherwise. The start limit runs on."""
    monkeypatch.setattr(module, "CONNECT", 10)  # both ends of 120 handshakes on one processor
    everybody = asyncio.Barrier(120)

    async def together(asked, writer):
        await everybody.wait()
        writer.write(http())

    async with Hop(certificates, EAST, together):
        async with asyncio.timeout(10):
            waiting = await asyncio.gather(*(wire.send("GET", URL, {}) for _ in range(120)))
        assert {exchange.status for exchange in waiting} == {200}
        for exchange in waiting:
            await exchange.close()


async def test_the_address_of_a_name_can_change(certificates, connect):
    places = {HOST: EAST}
    moving = connect({})
    moving.find = lambda name: address(places[name])
    wire = Wire(moving)
    async with (
        Hop(certificates, EAST, says(http(b"first"))),
        Hop(certificates, WEST, says(http(b"second")), name=EAST),
    ):
        assert await (await wire.send("GET", URL, {})).read() == b"first"
        places[HOST] = WEST
        assert await (await wire.send("GET", URL, {})).read() == b"second"
