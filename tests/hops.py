"""Next hops made by hand: TLS servers on loopback that answer as a test tells them."""

import asyncio
import contextlib
import json
from dataclasses import dataclass, field

from sessions import address, context

from abr.pki import client_context, server_context
from abr.transport import ByAddress, Place

GATEWAY, AGENT = 8443, 9443


@dataclass
class Asked:
    method: str
    path: str
    headers: dict[str, str]
    body: bytes = b""

    @property
    def json(self):
        return json.loads(self.body)


@dataclass
class Hop:
    """The gateway or the agent of a domain. `answer` gets each request and a StreamWriter."""

    folder: object  # with the certificates
    domain: str
    answer: object
    port: int = GATEWAY
    name: str | None = None  # in the certificate, if it is not the one of the gateway
    ca: str = "ca"
    asked: list = field(default_factory=list)
    connections: list = field(default_factory=list)  # the other ends

    async def __aenter__(self):
        certificate = self.name or self.domain
        tls = context(server_context, self.folder, certificate, "http/1.1", self.ca)
        self._server = await asyncio.start_server(
            self._accepted, address(self.domain), self.port, ssl=tls
        )
        return self

    async def __aexit__(self, *error):
        self._server.close()
        self._server.abort_clients()

    async def _accepted(self, reader, writer):
        self.connections.append(writer.get_extra_info("peername")[0])
        with contextlib.suppress(asyncio.IncompleteReadError, ConnectionError):
            while not writer.is_closing():
                self.asked.append(await _request(reader))
                await self.answer(self.asked[-1], writer)
                await writer.drain()
        writer.close()


async def _request(reader):
    head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1").split("\r\n")
    method, path, _ = head[0].split(" ")
    headers = dict(line.split(": ", 1) for line in head[1:-2])
    headers = {name.lower(): value for name, value in headers.items()}
    body = await reader.readexactly(int(headers.get("content-length", 0)))
    return Asked(method, path, headers, body)


def http(body=b"", status=200, **headers):
    """One whole answer."""
    body = body if isinstance(body, bytes) else json.dumps(body).encode()
    headers = {"content_type": "application/json", "content_length": len(body)} | headers
    lines = [f"{name.replace('_', '-')}: {value}" for name, value in headers.items()]
    return "\r\n".join([f"HTTP/1.1 {status} X", *lines, "", ""]).encode() + body


STREAM = b"HTTP/1.1 200 OK\r\ncontent-type: text/event-stream\r\ntransfer-encoding: chunked\r\n\r\n"
STREAM_END = b"0\r\n\r\n"


def chunk(data):
    return b"%x\r\n%s\r\n" % (len(data), data)


def says(*answers):
    """Answers in turn with these octets, and with the last ones from then on."""
    left = list(answers)

    async def answer(asked, writer):
        writer.write(left.pop(0) if len(left) > 1 else left[0])

    return answer


def place(name):
    """Where gw.<domain> or agent.<domain> is in the tests."""
    kind, _, domain = name.partition(".")
    return address(domain), GATEWAY if kind == "gw" else AGENT


def transport(folder, domain, find=place, ca="ca"):
    """What the gateway of a domain uses to reach others."""

    async def found(name):
        there = find(name)
        return there and Place(*there, address(domain))

    return ByAddress(found, context(client_context, folder, domain, "http/1.1", ca))
