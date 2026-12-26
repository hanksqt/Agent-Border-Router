"""One request to a gateway or an agent, and what became of it (Section 3.20).

Whether a request can be tried again depends on one fact: did anything leave this host? Every way
to fail here ends as NotSent or TooLate, which are certain, or as Lost, which leaves it open.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from typing import Any

import httpx

CONNECT = 1.0  # seconds, for TCP and TLS together
READ = 60.0  # seconds of silence
WRITE = 5.0
MAX_ANSWER = 10 * 1024 * 1024  # octets, of an answer or of one event in a stream

_EVENT_END = re.compile(rb"(?>\r\n|\n|\r){2}")  # a blank line, whatever its line ends are


class NotSent(Exception):
    """No octet of the request left this host."""


class Gone(NotSent):
    """The target was declared down before. No connection failed."""


class TooLate(Exception):
    """The start limit had passed, so no octet of the request left this host."""


class Lost(Exception):
    """The request was sent and there is no whole answer."""


class Exchange:
    """A request under way and its answer. Use `read` or `events` once, or `close` it."""

    def __init__(self, host: str, under_way: set[Exchange]) -> None:
        self.host = host
        self.sent = False
        self.socket: Any = None  # httpcore leaves it open when a TLS handshake is given up
        self._gone = False
        self._scope: asyncio.Timeout | None = None  # of the step we wait for right now
        self._under_way = under_way
        under_way.add(self)

    def begin(self, response: httpx.Response) -> None:
        self.status = response.status_code
        self.headers = response.headers
        self.headers.encoding = "latin-1"  # any octets, and they can be written again
        self._response = response
        self._body = response.aiter_raw()

    async def read(self) -> bytes:
        body = bytearray()
        try:
            while (chunk := await self._next()) is not None:
                body += chunk
                if len(body) > MAX_ANSWER:
                    raise Lost("the answer has more than 10 MiB")
        finally:
            await self.close()
        return bytes(body)

    async def events(self) -> AsyncIterator[bytes]:
        """A stream event by event, each with its blank line, so it never breaks inside one."""
        waiting = bytearray()
        try:
            while (chunk := await self._next()) is not None:
                start = max(len(waiting) - 1, 0)  # a line end may be here already
                waiting += chunk
                while end := _EVENT_END.search(waiting, start):
                    yield bytes(waiting[: end.end()])
                    del waiting[: end.end()]
                    start = 0
                if len(waiting) > MAX_ANSWER:
                    raise Lost("one event has more than 10 MiB")
            if waiting:
                yield bytes(waiting)
        finally:
            await self.close()

    async def close(self) -> None:
        self._under_way.discard(self)
        if hasattr(self, "_response"):
            await self._response.aclose()
        elif self.socket:
            await self.socket.aclose()

    def abandon(self) -> None:
        """The target is gone: whatever we wait for ends now, and so does every later step."""
        self._gone = True
        if self._scope and not self._scope.expired():
            self._scope.reschedule(0)

    def leaving(self) -> None:
        """The next octet is the first one of the request."""
        self.sent = True
        if self._scope:
            self._scope.reschedule(None)

    async def wait[T](self, step: Awaitable[T], limit: float | None = None) -> T:
        try:
            async with asyncio.timeout(0 if self._gone else limit) as self._scope:
                return await step
        except (httpx.RequestError, OSError) as error:  # OSError includes TimeoutError, SSLError
            why = "declared down" if self._gone else f"{type(error).__name__}: {error}"
            if self.sent:
                raise Lost(why) from error
            raise (Gone if self._gone else NotSent)(why) from error
        finally:
            self._scope = None

    async def _next(self) -> bytes | None:
        return await self.wait(anext(self._body, None))


class Wire:
    """Sends requests, and ends those that wait for somebody who is gone."""

    def __init__(
        self, transport: httpx.AsyncBaseTransport, clock: Callable[[], float] = time.time
    ) -> None:
        self._transport = transport
        self._clock = clock
        self._under_way: set[Exchange] = set()

    async def send(
        self,
        method: str,
        url: str,
        headers: Sequence[tuple[bytes, bytes]],
        content: bytes = b"",
        start_by: int | None = None,  # milliseconds since 1970
    ) -> Exchange:
        """Returns when the head of the answer is here. Raises NotSent, TooLate or Lost."""

        async def trace(step: str, info: dict[str, Any]) -> None:
            if step == "connection.connect_tcp.complete":
                exchange.socket = info["return_value"]
            elif step == "http11.send_request_headers.started":  # TCP and TLS are up
                if start_by is not None and self._clock() * 1000 > start_by:
                    raise TooLate
                exchange.leaving()

        # The transport itself and no httpx.AsyncClient: that one would keep cookies of one
        # caller for the next, follow redirects and add headers
        limits = {"connect": None, "read": READ, "write": WRITE, "pool": None}
        request = httpx.Request(
            method,
            url,
            headers=headers,
            content=content,
            extensions={"timeout": limits, "trace": trace},
        )
        exchange = Exchange(request.url.host, self._under_way)
        try:
            answer = self._transport.handle_async_request(request)
            exchange.begin(await exchange.wait(answer, CONNECT))
        except BaseException:
            await exchange.close()
            raise
        return exchange

    def gone(self, host: str) -> None:
        """The host was declared down, by its session or by its probes."""
        for exchange in self._under_way:
            if exchange.host == host:
                exchange.abandon()
