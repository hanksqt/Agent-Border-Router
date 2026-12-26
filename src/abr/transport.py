"""An httpx transport that connects by address and checks the certificate by name."""

from __future__ import annotations

import ssl
from collections.abc import Awaitable, Callable
from typing import NamedTuple

import httpx

KEEP = 20.0  # seconds an idle connection stays open. MUST be less than the server's 75


class Place(NamedTuple):
    address: str
    port: int
    source: str | None = None  # our own address for it, if that matters


class ByAddress(httpx.AsyncBaseTransport):
    """Reaches the host in a URL at the address and port that `find` says, and never by proxy.

    httpx keeps connections by address, so each name has connections of its own. Otherwise one that
    was checked for a name would also carry requests for another name at the same address.
    """

    def __init__(
        self,
        find: Callable[[str], Awaitable[Place | None]],  # it may raise OSError
        context: ssl.SSLContext,  # for this transport only, httpx sets its ALPN
    ) -> None:
        self.find = find
        self._context = context
        self._pools: dict[str, httpx.AsyncHTTPTransport] = {}

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        name = request.url.host
        place = await self.find(name)
        if place is None:
            raise httpx.ConnectError(f"no address for {name}")
        if name not in self._pools:
            self._pools[name] = httpx.AsyncHTTPTransport(
                verify=self._context,
                trust_env=False,
                limits=httpx.Limits(keepalive_expiry=KEEP),
                local_address=place.source,
            )
        return await self._pools[name].handle_async_request(
            httpx.Request(
                request.method,
                request.url.copy_with(host=place.address, port=place.port),
                headers=request.headers,  # they already say Host: name
                stream=request.stream,
                extensions={**request.extensions, "sni_hostname": name},
            )
        )

    async def aclose(self) -> None:
        for pool in self._pools.values():
            await pool.aclose()
