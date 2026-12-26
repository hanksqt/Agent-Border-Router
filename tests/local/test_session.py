"""Sessions over real sockets: TCP, TLS and the state machine together."""

import asyncio
import contextlib
import socket
import struct
import time

import pytest
from sessions import (
    CUSTOMER,
    EAST,
    HUB,
    PORT,
    PROVIDER,
    WEST,
    Gateway,
    Neighbor,
    address,
    listening,
    until,
)
from vectors import AT_HUB, OCTETS

from abr.session.fsm import State
from abr.wire.messages import Keepalive, Notification, Open, Update

GOOD = Update(route=AT_HUB)


def state(gateway, neighbor):
    return gateway.manager.state(neighbor)


async def test_two_gateways_come_up_and_send_each_other_end_of_rib(certificates):
    async with (
        Gateway(certificates, HUB, {EAST: PROVIDER}) as hub,
        Gateway(certificates, EAST, {HUB: CUSTOMER}) as east,
    ):
        both = ((hub, EAST), (east, HUB))
        took = await until(lambda: all(state(g, n) is State.ESTABLISHED for g, n in both))
        await until(lambda: all(len(g.core.seen) == 2 for g, _ in both))
        for gateway, neighbor in both:
            assert gateway.core.seen == [("up", neighbor), ("received", neighbor, Update())]
            (up,) = gateway.events("session_up")
            assert (up["neighbor"], up["hold"]) == (neighbor, 3)
            assert gateway.writer(neighbor).get_extra_info("peername")[0] == address(neighbor)
            tls = gateway.writer(neighbor).get_extra_info("ssl_object")
            assert (tls.version(), tls.selected_alpn_protocol()) == ("TLSv1.3", "abrp/1")
            status = gateway.manager.status(neighbor)
            assert status.state is State.ESTABLISHED
            assert 0 < status.seconds < 1
            # OPEN, KEEPALIVE and the End-of-RIB
            assert (status.received, status.sent) == (3, 3)
        print(f"ESTABLISHED after {took:.2f} s")


async def test_a_quiet_session_outlives_all_its_timers_without_being_busy(certificates):
    async with (
        Gateway(certificates, HUB, {EAST: PROVIDER}) as hub,
        Gateway(certificates, EAST, {HUB: CUSTOMER}) as east,
    ):
        await until(lambda: len(hub.core.seen) == len(east.core.seen) == 2)
        await asyncio.sleep(0.1)  # now both have said everything
        asked = []
        hub.core.next_update = asked.append
        await asyncio.sleep(6.5)  # hold time 3 s, send hold time 6 s
        assert hub.events("session_down") == east.events("session_down") == []
        assert asked == []


async def test_session_up_says_how_long_it_took(certificates):
    async with Gateway(certificates, HUB, {EAST: PROVIDER}) as hub:
        east = await Neighbor.connect(certificates, EAST, HUB)
        await asyncio.sleep(0.2)
        await east.establish(CUSTOMER)
        assert 190 <= hub.events("session_up")[0]["ms"] <= 500


async def test_two_providers_do_not_fit_and_say_so_with_2_11(certificates):
    async with (
        Gateway(certificates, HUB, {EAST: PROVIDER}) as hub,
        Gateway(certificates, EAST, {HUB: PROVIDER}) as east,
    ):
        await until(lambda: hub.events("refused") and east.events("dial_failed"))
        assert "2/11" in hub.events("refused")[0]["error"]
        assert "2/11" in east.events("dial_failed")[0]["error"]
        assert hub.core.seen == east.core.seen == []


async def test_an_open_with_another_domain_than_the_certificate_is_2_2(certificates):
    answers = []

    async def west_says_east(neighbor):
        neighbor.send(Open(3, CUSTOMER, bytes(8), EAST))
        answers.extend([await neighbor.read(), await neighbor.read(), await neighbor.read()])

    async with (
        listening(certificates, WEST, west_says_east),
        Gateway(certificates, HUB, {WEST: PROVIDER}) as hub,
    ):
        await until(lambda: len(answers) == 3)
        first, second, end = answers[:3]
        assert isinstance(first, Open)
        assert (second.code, second.subcode, end) == (2, 2, None)
        assert hub.core.seen == []


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("4143 01 04 0008 0000", (1, 1)),
        ("4142 02 04 0008 0000", (1, 2)),
        ("4142 01 04 0007 0000", (1, 3)),
        ("4142 01 09 0008 0000", (1, 4)),
    ],
)
async def test_a_bad_header_is_answered_with_its_code(certificates, header, expected):
    async with Gateway(certificates, HUB, {EAST: PROVIDER}) as hub:
        east = await Neighbor.connect(certificates, EAST, HUB)
        await east.establish(CUSTOMER)
        east.send(bytes.fromhex(header))
        last = await east.read()
        assert (last.code, last.subcode) == expected
        assert await east.read() is None
        assert hub.core.seen[-1] == ("down", EAST)


async def test_a_broken_attribute_costs_one_route_and_not_the_session(certificates):
    broken = OCTETS["update_hop_1"].replace(bytes.fromhex("8001002c"), bytes.fromhex("8009002c"))
    async with Gateway(certificates, HUB, {EAST: PROVIDER}) as hub:
        east = await (await Neighbor.connect(certificates, EAST, HUB)).establish(CUSTOMER)
        east.send(broken, GOOD)
        await until(lambda: len(hub.core.seen) == 3)
        up, unusable, received = hub.core.seen
        assert unusable[:2] == ("unusable", EAST)
        assert unusable[2].capability == AT_HUB.capability
        assert received == ("received", EAST, GOOD)
        assert await east.read() == Keepalive()
        assert state(hub, EAST) is State.ESTABLISHED
        east.close()


async def test_a_second_connection_replaces_the_first_and_its_routes_stay(certificates):
    async with Gateway(certificates, HUB, {EAST: PROVIDER}) as hub:
        old = await (await Neighbor.connect(certificates, EAST, HUB)).establish(CUSTOMER)
        old.send(GOOD)
        await until(lambda: len(hub.core.seen) == 2)
        new = await (await Neighbor.connect(certificates, EAST, HUB)).establish(CUSTOMER)
        goodbye = await old.read()
        assert (goodbye.code, goodbye.subcode) == (6, 7)
        assert await old.read() is None
        new.send(GOOD)
        old.close()
        await until(lambda: len(hub.core.seen) == 5)
        await asyncio.sleep(0.3)  # whatever the old connection still does, it does now
        assert [entry[0] for entry in hub.core.seen] == [
            *("up", "received"),
            *("down", "up", "received"),
        ]
        assert len(hub.events("session_replaced")) == 1
        assert state(hub, EAST) is State.ESTABLISHED
        new.close()


async def test_of_many_connections_at_the_same_time_exactly_one_survives(certificates):
    async with Gateway(certificates, HUB, {EAST: PROVIDER}) as hub:
        await (await Neighbor.connect(certificates, EAST, HUB)).establish(CUSTOMER)
        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(Neighbor.connect(certificates, EAST, HUB)) for _ in range(5)]

        async def survives(neighbor):
            with contextlib.suppress(AssertionError, ConnectionError, ValueError):
                await neighbor.establish(CUSTOMER)
                return await neighbor.read() == Keepalive()
            return False

        assert sum(await asyncio.gather(*(survives(task.result()) for task in tasks))) == 1
        assert state(hub, EAST) is State.ESTABLISHED
        calls = [entry[0] for entry in hub.core.seen]
        assert calls.count("up") == calls.count("down") + 1


async def test_shut_says_goodbye_and_open_brings_the_session_back(certificates):
    async with (
        Gateway(certificates, HUB, {EAST: PROVIDER}) as hub,
        Gateway(certificates, EAST, {HUB: CUSTOMER}) as east,
    ):
        await until(lambda: state(east, HUB) is State.ESTABLISHED)
        hub.manager.shut(EAST)
        assert state(hub, EAST) is State.IDLE
        await until(lambda: state(east, HUB) is not State.ESTABLISHED)
        assert "6/2" in east.events("session_down")[0]["why"]
        await asyncio.sleep(1)
        assert state(hub, EAST) is State.IDLE
        assert hub.events("refused")
        hub.manager.open(EAST)
        await until(lambda: state(hub, EAST) is State.ESTABLISHED, 6)


async def test_a_gateway_that_stops_says_goodbye(certificates):
    async with Gateway(certificates, EAST, {HUB: CUSTOMER}) as east:
        async with Gateway(certificates, HUB, {EAST: PROVIDER}) as hub:
            await until(lambda: state(east, HUB) is state(hub, EAST) is State.ESTABLISHED)
            connection = hub.writer(EAST).get_extra_info("socket")
        assert connection.fileno() == -1
        await until(lambda: east.events("session_down"))
        assert "6/2" in east.events("session_down")[0]["why"]


async def test_a_neighbor_that_does_not_answer_a_goodbye_gets_a_second_and_no_more(certificates):
    async with Gateway(certificates, HUB, {EAST: PROVIDER}) as hub:
        east = await (await Neighbor.connect(certificates, EAST, HUB)).establish(CUSTOMER)
        connection = hub.writer(EAST).get_extra_info("socket")
        east.writer.transport.pause_reading()
        hub.manager.shut(EAST)
        assert 0.9 <= await until(lambda: connection.fileno() == -1) <= 1.5


async def test_a_reset_connection_is_an_ordinary_end(certificates, caplog):
    async with Gateway(certificates, HUB, {EAST: PROVIDER}) as hub:
        east = await (await Neighbor.connect(certificates, EAST, HUB)).establish(CUSTOMER)
        reset = struct.pack("ii", 1, 0)
        connection = east.writer.get_extra_info("socket")
        connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, reset)
        east.writer.transport.abort()
        assert await until(lambda: hub.events("session_down")) < 0.5
        assert "reset by peer" in hub.events("session_down")[0]["why"]
        assert not caplog.records
        await (await Neighbor.connect(certificates, EAST, HUB)).establish(CUSTOMER)
        assert [event["ev"] for event in hub.events()] == [
            *("session_up", "session_down"),  # the first
            "session_up",  # the second, which replaced nothing
        ]


async def test_a_busy_neighbor_does_not_keep_everybody_else_waiting(certificates):
    async with Gateway(certificates, HUB, {EAST: PROVIDER}) as hub:
        east = await (await Neighbor.connect(certificates, EAST, HUB)).establish(CUSTOMER)
        handled = []
        hub.core.received = lambda domain, update: handled.append(time.sleep(0.005))
        east.send(*[GOOD] * 100)
        longest = 0
        while len(handled) < 100:
            before = len(handled)
            await asyncio.sleep(0)
            longest = max(longest, len(handled) - before)
        assert longest == 1


@pytest.mark.parametrize(
    "says", [b"", b"GET / HTTP/1.1\r\n\r\n", OCTETS["open"]], ids=["nothing", "HTTP", "ABRP"]
)
async def test_a_client_that_does_not_speak_tls_is_dropped(certificates, says):
    async with Gateway(certificates, HUB, {EAST: PROVIDER}) as hub:
        reader, writer = await asyncio.open_connection(address(HUB), PORT)
        writer.write(says)
        assert await asyncio.wait_for(reader.read(), 3) == b""  # 2 s if it says nothing at all
        writer.close()
        (refused,) = hub.events("refused")
        assert refused["who"].startswith("127.")
        await (await Neighbor.connect(certificates, EAST, HUB)).establish(CUSTOMER)


async def test_a_client_that_resets_its_connection_at_once_does_no_harm(certificates, caplog):
    async with Gateway(certificates, HUB, {EAST: PROVIDER}) as hub:
        for _ in range(20):
            with socket.create_connection((address(HUB), PORT)) as scanner:
                scanner.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        await until(lambda: len(hub.events("refused")) == 20)
        await (await Neighbor.connect(certificates, EAST, HUB)).establish(CUSTOMER)
        assert not caplog.records


async def test_an_error_in_our_own_code_ends_the_session_and_not_the_gateway(certificates, caplog):
    async with Gateway(certificates, HUB, {EAST: PROVIDER}) as hub:

        def broken(domain, update):
            raise RuntimeError("a mistake in the core")

        hub.core.received = broken
        east = await (await Neighbor.connect(certificates, EAST, HUB)).establish(CUSTOMER)
        east.send(GOOD)
        assert await east.read() is None
        assert hub.core.seen[-1] == ("down", EAST)
        assert "internal error" in hub.events("session_down")[0]["why"]
        assert "a mistake in the core" in caplog.text
        await (await Neighbor.connect(certificates, EAST, HUB)).establish(CUSTOMER)


async def test_a_neighbor_with_too_many_routes_is_shut_out(certificates):
    async with Gateway(certificates, HUB, {EAST: PROVIDER}, max_routes=0) as hub:
        east = await (await Neighbor.connect(certificates, EAST, HUB)).establish(CUSTOMER)
        east.send(GOOD)
        last = await east.read()
        assert isinstance(last, Notification)
        assert (last.code, last.subcode) == (6, 1)
        again = await Neighbor.connect(certificates, EAST, HUB)
        assert await again.read() is None
        assert state(hub, EAST) is State.IDLE
