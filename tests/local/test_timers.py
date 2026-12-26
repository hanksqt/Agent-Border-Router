"""The timers of Section 3.12 with real clocks, sockets and processes."""

import asyncio
import contextlib
import os
import signal
import socket
import sys
import time
from pathlib import Path

from sessions import (
    CUSTOMER,
    EAST,
    HUB,
    PORT,
    PROVIDER,
    Gateway,
    Neighbor,
    address,
    client_context,
    context,
    until,
)
from vectors import AT_HUB

from abr.session.fsm import State
from abr.wire.messages import Keepalive, Notification, Open, Update

HERE = Path(__file__).parent


async def test_a_frozen_neighbor_is_down_after_the_hold_time_and_comes_back(certificates):
    async with Gateway(certificates, HUB, {EAST: PROVIDER}) as hub:
        environment = os.environ | {"PYTHONPATH": str(HERE.parent)}
        east = await asyncio.create_subprocess_exec(
            *(sys.executable, HERE / "frozen.py", certificates), env=environment
        )
        try:
            await until(lambda: hub.manager.state(EAST) is State.ESTABLISHED, 10)
            await asyncio.sleep(1.5)
            connection = hub.writer(EAST).get_extra_info("socket")
            east.send_signal(signal.SIGSTOP)
            took = await until(lambda: hub.manager.state(EAST) is State.IDLE)
            assert 2.0 <= took <= 3.5
            assert await until(lambda: connection.fileno() == -1) < 0.1  # nobody would answer
            assert hub.events("session_down")[0]["why"] == "hold timer expired"
            east.send_signal(signal.SIGCONT)
            await until(lambda: hub.manager.state(EAST) is State.ESTABLISHED)
        finally:
            east.kill()
            await east.wait()
    print(f"down after {took:.1f} s")


async def test_wake_ups_with_nothing_to_send_do_not_starve_the_keepalive(certificates):
    async with (
        Gateway(certificates, HUB, {EAST: PROVIDER}) as hub,
        Gateway(certificates, EAST, {HUB: CUSTOMER}) as east,
    ):
        await until(lambda: east.manager.state(HUB) is State.ESTABLISHED)
        started, wake_ups = time.monotonic(), 0
        while time.monotonic() < started + 5:
            hub.core.on_change(EAST)
            east.core.on_change(HUB)
            wake_ups += 1
            await asyncio.sleep(0.004)
        assert wake_ups >= 1000
        assert hub.events("session_down") == east.events("session_down") == []


async def test_a_neighbor_that_stops_reading_is_dropped_after_the_send_hold_time(certificates):
    async with Gateway(certificates, HUB, {EAST: PROVIDER}) as hub:
        connection = socket.socket()
        connection.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        connection.connect((address(HUB), PORT))
        connection.setblocking(False)
        tls = context(client_context, certificates, EAST)
        reader, writer = await asyncio.open_connection(
            sock=connection, ssl=tls, server_hostname=f"gw.{HUB}"
        )
        east = await Neighbor(EAST, reader, writer).establish(CUSTOMER)

        async def still_talks():
            while True:
                east.send(Keepalive())
                await asyncio.sleep(1)

        talk = asyncio.create_task(still_talks())
        ours = hub.writer(EAST).get_extra_info("socket")
        ours.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
        writer.transport.set_read_buffer_limits(high=1)
        writer.transport.pause_reading()
        handed_out = []
        hub.core.next_update = lambda domain: handed_out.append(1) or Update(route=AT_HUB)
        hub.core.on_change(EAST)
        took = await until(lambda: hub.manager.state(EAST) is State.IDLE, 10)
        assert 6.0 <= took <= 7.5
        assert "send hold timer expired" in hub.events("session_down")[0]["why"]
        assert len(handed_out) < 300  # 406 octets each. They wait in the core, not in a buffer
        talk.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await talk
    print(f"dropped after {took:.1f} s, {len(handed_out)} updates handed out")


async def test_a_neighbor_that_never_sends_open_is_told_so_after_the_open_timer(certificates):
    async with Gateway(certificates, HUB, {EAST: PROVIDER}):
        east = await Neighbor.connect(certificates, EAST, HUB)
        started = time.monotonic()
        assert isinstance(await east.read(), Open)
        assert await east.read() == Notification(4, 0, "open timer expired")
        assert 4.9 <= time.monotonic() - started <= 6
        assert await east.read() is None
