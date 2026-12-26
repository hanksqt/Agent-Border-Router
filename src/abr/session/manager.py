"""Sessions over TCP and TLS (Sections 3.3, 3.11, 3.12 and 3.17).

This is the only module that opens ABRP sockets. The state machine decides, this module carries out
its actions at once and never waits in between. So when a new connection replaces an old one, the
old one is completely gone before the new one starts.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import ssl
import time
from collections.abc import Awaitable, Callable, Coroutine, Iterable
from dataclasses import dataclass
from typing import Protocol

from abr.events import EventLog
from abr.pki import peer_name
from abr.session.fsm import (
    Action,
    Close,
    Deliver,
    Dial,
    Reset,
    Send,
    SessionConfig,
    SessionDown,
    SessionFsm,
    SessionUp,
    State,
)
from abr.wire.codec import (
    HEADER_OCTETS,
    UnusableRoute,
    WireError,
    decode_body,
    decode_header,
    encode,
)
from abr.wire.messages import Message, Update

ALPN = "abrp/1"
CONNECT_TIME = 2.0  # for the TCP and TLS handshake together
GOODBYE_TIME = 1.0  # for the last message of a connection to leave

_log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ManagerConfig:
    address: str  # ours, to listen on and to dial from
    port: int
    server_context: ssl.SSLContext  # both contexts offer ALPN
    client_context: ssl.SSLContext
    neighbors: Iterable[SessionConfig]
    find: Callable[[str], Awaitable[tuple[str, int]]]  # address and port of a neighbor
    on_down: Callable[[str], None] = lambda domain: None  # after the core knows it


@dataclass(frozen=True, slots=True)
class Status:
    """A session as the operator sees it."""

    state: State
    seconds: float  # in this state
    received: int  # messages since the gateway started
    sent: int


class Core(Protocol):
    """What a session needs from the routing core."""

    on_change: Callable[[str], None]  # set by the session manager

    def neighbor_up(self, domain: str) -> None: ...
    def neighbor_down(self, domain: str) -> None: ...
    def received(self, domain: str, update: Update) -> None: ...
    def unusable(self, domain: str, error: UnusableRoute) -> None: ...
    def next_update(self, domain: str) -> Update | None: ...


class _Peer:
    """One neighbor with its state machine, and its connection if there is one."""

    def __init__(self, config: SessionConfig) -> None:
        self.name = config.neighbor
        self.fsm = SessionFsm(config, time.monotonic)
        self.timer: asyncio.TimerHandle | None = None
        self.writer: asyncio.StreamWriter | None = None
        self.tasks: set[asyncio.Task[None]] = set()  # the dial, or the two loops
        self.work = asyncio.Event()  # there may be something to send
        self.received = self.sent = 0  # messages

    def send(self, writer: asyncio.StreamWriter, message: Message) -> None:
        writer.write(encode(message))
        self.sent += 1


class SessionManager:
    def __init__(self, config: ManagerConfig, core: Core, events: EventLog) -> None:
        self.listening = asyncio.Event()
        self._config = config
        self._core = core
        self._events = events
        self._peers = {neighbor.neighbor: _Peer(neighbor) for neighbor in config.neighbors}
        self._tasks: set[asyncio.Task[None]] = set()  # asyncio itself holds only weak references
        core.on_change = lambda domain: self._peers[domain].work.set()

    async def run(self) -> None:
        """Listens and dials until it is cancelled, then says goodbye to every neighbor."""
        config = self._config
        server = await asyncio.start_server(self._accepted, config.address, config.port)
        self.listening.set()
        for peer in self._peers.values():
            self._arm(peer)
        try:
            await asyncio.get_running_loop().create_future()
        finally:
            server.close()
            for domain in self._peers:
                self.shut(domain)
            while self._tasks:
                await asyncio.wait(self._tasks)

    def state(self, domain: str) -> State:
        return self._peers[domain].fsm.state

    def status(self, domain: str) -> Status:
        peer = self._peers[domain]
        seconds = time.monotonic() - peer.fsm.since
        return Status(peer.fsm.state, seconds, peer.received, peer.sent)

    def shut(self, domain: str) -> None:
        """Ends the session. The neighbor stays down until open()."""
        peer = self._peers[domain]
        self._perform(peer, peer.fsm.shut())

    def open(self, domain: str) -> None:
        peer = self._peers[domain]
        peer.fsm.open()
        self._arm(peer)

    # From a connection to the first message

    async def _dial(self, peer: _Peer) -> None:
        config = self._config
        try:
            host, port = await config.find(peer.name)
            async with asyncio.timeout(CONNECT_TIME):
                reader, peer.writer = await asyncio.open_connection(
                    host,
                    port,
                    local_addr=(config.address, 0),
                    ssl=config.client_context,
                    server_hostname=f"gw.{peer.name}",
                )
            _check_alpn(peer.writer)
        except Exception as error:  # whatever it was, the next dial must be scheduled
            self._perform(peer, peer.fsm.closed(_text(error)))
        else:
            self._begin(peer, reader, peer.writer)

    def _accepted(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._start(self._greet(reader, writer))

    async def _greet(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """A connection from outside gets no ABRP message before it passed all checks of 3.3."""
        who = (writer.get_extra_info("peername") or ["somebody who left at once"])[0]
        try:
            async with asyncio.timeout(CONNECT_TIME):
                # Done here and not by start_server, which would keep a failed handshake to itself
                await writer.start_tls(self._config.server_context)
            peer = self._identify(writer)
            if peer.writer:
                self._events.write("session_replaced", neighbor=peer.name)
                self._perform(peer, peer.fsm.replaced())
            self._begin(peer, reader, writer)
        except Exception as error:
            self._events.write("refused", who=who, error=_text(error))
            self._let_go(writer)

    def _identify(self, writer: asyncio.StreamWriter) -> _Peer:
        _check_alpn(writer)
        name = peer_name(writer.get_extra_info("ssl_object"))
        for peer in self._peers.values():
            if name == f"gw.{peer.name}":
                if peer.fsm.accepts():
                    return peer
                raise ConnectionRefusedError(f"{name} may not connect now")
        raise ConnectionRefusedError(f"no neighbor has the certificate name {name}")

    def _begin(
        self, peer: _Peer, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        # drain() then waits until nothing is left in our buffer, so updates do not pile up there
        writer.transport.set_write_buffer_limits(high=1)
        peer.writer = writer
        self._perform(peer, peer.fsm.connected())
        self._start(self._repeat(peer, lambda: self._read(peer, reader)), peer)

    # The two loops of a session

    async def _repeat(self, peer: _Peer, step: Callable[[], Awaitable[None]]) -> None:
        """Runs until the end of the session cancels it. If it fails, that is the end."""
        try:
            while True:
                await step()
                await asyncio.sleep(0)  # a busy neighbor must not keep the others waiting
        except EOFError:
            first = peer.fsm.state is State.OPEN_SENT
            why = "end of file before any message" if first else "end of file"
        except OSError as error:
            why = _text(error)
        except Exception as error:
            _log.exception("session with %s", peer.name)
            why = f"internal error: {_text(error)}"
        self._perform(peer, peer.fsm.closed(why))

    async def _read(self, peer: _Peer, reader: asyncio.StreamReader) -> None:
        message: Message | WireError | UnusableRoute
        try:
            kind, length = decode_header(await reader.readexactly(HEADER_OCTETS))
            message = decode_body(kind, await reader.readexactly(length - HEADER_OCTETS))
        except (WireError, UnusableRoute) as error:
            message = error
        peer.received += 1
        self._perform(peer, peer.fsm.received(message))

    async def _write(self, peer: _Peer, writer: asyncio.StreamWriter) -> None:
        update = self._core.next_update(peer.name)
        if update is None:
            await peer.work.wait()
            peer.work.clear()
            return
        peer.send(writer, update)
        peer.fsm.sending()  # this and sent() only put things off, so the timer can stay as it is
        await writer.drain()
        peer.fsm.sent()

    # What the state machine decided

    def _perform(self, peer: _Peer, actions: list[Action]) -> None:
        try:
            for action in actions:
                match action:
                    case Dial():
                        self._start(self._dial(peer), peer)
                    case Send(message) if peer.writer:
                        peer.send(peer.writer, message)
                    case Close(why) | Reset(why):
                        for task in peer.tasks:
                            task.cancel()
                        if peer.writer:
                            self._let_go(peer.writer, at_once=isinstance(action, Reset))
                            peer.writer = None
                        if not isinstance(actions[-1], SessionDown):
                            ev = "dial_failed" if peer.fsm.config.dials else "refused"
                            self._events.write(ev, neighbor=peer.name, error=why)
                    case SessionUp(hold, seconds) if writer := peer.writer:
                        ms = round(seconds * 1000)
                        self._events.write("session_up", neighbor=peer.name, hold=hold, ms=ms)
                        self._core.neighbor_up(peer.name)
                        self._start(self._repeat(peer, lambda: self._write(peer, writer)), peer)
                    case SessionDown(why):
                        self._events.write("session_down", neighbor=peer.name, why=why)
                        self._core.neighbor_down(peer.name)
                        self._config.on_down(peer.name)
                    case Deliver(UnusableRoute() as error):
                        self._core.unusable(peer.name, error)
                    case Deliver(Update() as update):
                        self._core.received(peer.name, update)
        finally:
            self._arm(peer)

    def _arm(self, peer: _Peer) -> None:
        """One timer per neighbor, always set to the next thing that is due."""
        if peer.timer:
            peer.timer.cancel()
            peer.timer = None
        due = peer.fsm.deadline()
        if due is not None:
            peer.timer = asyncio.get_running_loop().call_later(
                due - time.monotonic(), lambda: self._perform(peer, peer.fsm.tick())
            )

    # Tasks and connections

    def _start(self, work: Coroutine[None, None, None], peer: _Peer | None = None) -> None:
        task = asyncio.create_task(work)
        for tasks in (self._tasks, peer.tasks) if peer else (self._tasks,):
            tasks.add(task)
            task.add_done_callback(tasks.discard)

    def _let_go(self, writer: asyncio.StreamWriter, *, at_once: bool = False) -> None:
        async def finish() -> None:
            with contextlib.suppress(OSError):
                async with asyncio.timeout(GOODBYE_TIME):
                    await writer.wait_closed()
            writer.transport.abort()

        if at_once:
            writer.transport.abort()
        writer.close()
        self._start(finish())


def _check_alpn(writer: asyncio.StreamWriter) -> None:
    """Without a common protocol the handshake succeeds anyway, so both sides look (2.7)."""
    chosen = writer.get_extra_info("ssl_object").selected_alpn_protocol()
    if chosen != ALPN:
        raise ConnectionRefusedError(f"ALPN is {chosen}, expected {ALPN}")


def _text(error: Exception) -> str:
    return str(error) or type(error).__name__
