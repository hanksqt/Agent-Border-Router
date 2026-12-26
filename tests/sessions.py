"""Gateways and hand made neighbors on loopback addresses, for tests of sessions."""

import asyncio
import contextlib
import io
import json
import os
import time

from abr.events import EventLog
from abr.pki import client_context, create_ca, issue_leaf, server_context
from abr.session.fsm import SessionConfig
from abr.session.manager import ManagerConfig, SessionManager
from abr.wire.codec import decode, encode
from abr.wire.messages import Keepalive, Open, Role, Update

NOC, EAST, WEST = "noc.example", "east.example", "west.example"
HUB, ROGUE = "hub.example", "rogue.example"
NUMBER = {NOC: 10, EAST: 20, WEST: 30, HUB: 40, ROGUE: 66}
PORT = 61179
# The last two octets of every address: different in each test run, and never those of the lab.
# Child processes find them in their environment.
HOST = os.environ.setdefault(
    "ABR_TEST_HOST", f"{100 + os.getpid() // 250 % 150}.{1 + os.getpid() % 250}"
)


def address(domain):
    return f"127.{NUMBER[domain]}.{HOST}"


async def find(domain):
    return address(domain), PORT


def make_certificates(folder):
    """Two CAs that do not know each other, with the same names (Section 4.8)."""
    for name in ("ca", "other"):
        ca = create_ca(folder / name)
        for client in ("noc-ops", "noc-guest"):
            issue_leaf(ca, f"{client}.{NOC}", folder / name / f"{client}.{NOC}")
        for domain in NUMBER:
            issue_leaf(ca, f"gw.{domain}", folder / name / domain)
            issue_leaf(ca, f"agent.{domain}", folder / name / f"agent.{domain}")
    return folder


def context(build, folder, domain, alpn="abrp/1", ca="ca"):
    own = folder / ca / domain
    return build(own / "cert.pem", own / "key.pem", folder / "ca/ca.pem", alpn)


class StubCore:
    """A routing core that knows no routes: every full table is only an End-of-RIB."""

    def __init__(self):
        self.on_change = lambda domain: None
        self.queue = {}
        self.seen = []

    def neighbor_up(self, domain):
        self.seen.append(("up", domain))
        self.queue[domain] = [Update()]
        self.on_change(domain)

    def neighbor_down(self, domain):
        self.seen.append(("down", domain))
        self.queue.pop(domain, None)

    def received(self, domain, update):
        self.seen.append(("received", domain, update))

    def unusable(self, domain, error):
        self.seen.append(("unusable", domain, error))

    def next_update(self, domain):
        queue = self.queue.get(domain)
        return queue.pop(0) if queue else None


class Gateway:
    """A session manager with a stub core, or a real one. Use it with `async with`."""

    def __init__(self, folder, domain, neighbors, *, core=None, ca="ca", find=find, **settings):
        self.core = core or StubCore()
        self.log = io.StringIO()
        self.manager = SessionManager(
            ManagerConfig(
                address=address(domain),
                port=PORT,
                server_context=context(server_context, folder, domain, ca=ca),
                client_context=context(client_context, folder, domain, ca=ca),
                neighbors=[
                    SessionConfig(domain, name, role, os.urandom(8), "test", **settings)
                    for name, role in neighbors.items()
                ],
                find=find,
            ),
            self.core,
            EventLog(domain, self.log),
        )

    async def __aenter__(self):
        self.task = asyncio.create_task(self.manager.run())
        while not self.manager.listening.is_set():
            if self.task.done():
                self.task.result()  # raises whatever went wrong
            await asyncio.sleep(0)
        return self

    async def __aexit__(self, *error):
        self.task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self.task

    def writer(self, neighbor):
        return self.manager._peers[neighbor].writer

    def events(self, *names):
        found = [json.loads(line) for line in self.log.getvalue().splitlines()]
        return [event for event in found if event["ev"] in names or not names]


class Neighbor:
    """The other end of a session, driven message by message by a test."""

    opened = []  # closed after each test by tests/local/conftest.py

    def __init__(self, domain, reader, writer):
        self.domain, self.reader, self.writer = domain, reader, writer
        self.opened.append(writer)

    @classmethod
    async def connect(cls, folder, domain, to, **tls):
        reader, writer = await asyncio.open_connection(
            *(address(to), PORT),
            ssl=context(client_context, folder, domain, **tls),
            server_hostname=f"gw.{to}",
        )
        return cls(domain, reader, writer)

    def send(self, *messages):
        for message in messages:
            self.writer.write(message if isinstance(message, bytes) else encode(message))

    async def read(self):
        """The next message, or None at the end of the connection."""
        try:
            header = await asyncio.wait_for(self.reader.readexactly(8), 10)
            body = await self.reader.readexactly(int.from_bytes(header[4:6]) - 8)
        except asyncio.IncompleteReadError, ConnectionError, OSError:
            return None
        return decode(header + body)

    async def establish(self, role, **changes):
        """From OPEN to End-of-RIB."""
        values = {"hold_time": 3, "role": role, "boot_id": bytes(8), "domain": self.domain}
        self.send(Open(**(values | changes)), Keepalive())
        first, second, third = [await self.read() for _ in range(3)]
        assert isinstance(first, Open)
        assert (second, third) == (Keepalive(), Update())
        return self

    def close(self):
        self.writer.close()


@contextlib.asynccontextmanager
async def listening(folder, domain, talk, **tls):
    """A hand made neighbor that waits to be dialed. `talk` gets a Neighbor per connection."""

    async def accepted(reader, writer):
        with contextlib.suppress(ConnectionError):
            await talk(Neighbor(domain, reader, writer))
        writer.close()

    server = await asyncio.start_server(
        accepted, address(domain), PORT, ssl=context(server_context, folder, domain, **tls)
    )
    try:
        yield
    finally:
        server.close()


async def until(condition, limit=5.0):
    """Wait for a condition. Returns how long it took."""
    started = time.monotonic()
    while not condition():
        if time.monotonic() - started > limit:
            raise TimeoutError(f"still not true after {limit} s")
        await asyncio.sleep(0.005)
    return time.monotonic() - started


PROVIDER, CUSTOMER, PEER = Role.PROVIDER, Role.CUSTOMER, Role.PEER
