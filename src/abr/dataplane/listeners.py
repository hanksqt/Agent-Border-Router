"""The HTTPS listeners: one for our own clients, one for the gateways of our neighbors."""

from __future__ import annotations

import asyncio
import socket
import ssl
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send
from uvicorn.protocols.http.h11_impl import H11Protocol

from abr.dataplane import cards
from abr.dataplane.forward import Forwarder, Side
from abr.pki import peer_name

KEEP = 75  # seconds an idle connection stays open. MUST be more than the client's 20
GRACE = 5  # seconds that requests under way may still take when the gateway stops


def lan_app(forwarder: Forwarder) -> Starlette:
    async def catalog(request: Request) -> Response:
        return forwarder.catalog(request)

    return Starlette(routes=[*_routes(forwarder, "/cap", "lan"), Route("/catalog", catalog)])


def wan_app(forwarder: Forwarder) -> Starlette:
    return Starlette(routes=_routes(forwarder, "/fwd", "wan"))


def _routes(forwarder: Forwarder, path: str, side: Side) -> list[Route]:
    def on(handler: Callable[[Request, Side], Awaitable[Response]]) -> Callable[..., object]:
        async def endpoint(request: Request) -> Response:
            return await handler(request, side)

        return endpoint

    # Names contain a slash, so the longer path comes first
    return [
        Route(path + "/{name:path}" + cards.PATH, on(forwarder.card), methods=["GET"]),
        Route(path + "/{name:path}/", on(forwarder.handle), methods=["POST"]),  # some clients add /
        Route(path + "/{name:path}", on(forwarder.handle), methods=["POST"]),
    ]


def always(name: str, app: ASGIApp) -> ASGIApp:
    """The same app for clients without a certificate. They all have this name."""

    async def named(scope: Scope, receive: Receive, send: Send) -> None:
        await app({**scope, "state": {"peer": name}}, receive, send)

    return named


class _WithPeer(H11Protocol):
    """uvicorn does not tell an app who the client is, so this puts the name into its state."""

    def connection_made(self, transport: asyncio.Transport) -> None:  # type: ignore[override]
        super().connection_made(transport)
        sock = transport.get_extra_info("socket")
        if sock.family == socket.AF_INET:  # and not the unix socket of the admin API
            # asyncio does this too, but not for sockets from socket.create_server()
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        connection = transport.get_extra_info("ssl_object")
        self.app_state = {**self.app_state, "peer": connection and peer_name(connection)}

    def shutdown(self) -> None:
        super().shutdown()
        if self.transport.is_closing():  # nothing is under way here
            self.transport.abort()  # or TLS waits until the client says goodbye, too


class Listener(uvicorn.Server):
    """Serves one app with `serve([socket])`, until `should_exit` is set."""

    def __init__(self, app: ASGIApp, context: ssl.SSLContext | None = None) -> None:
        super().__init__(
            uvicorn.Config(
                app,
                http=_WithPeer,
                ws="none",
                lifespan="off",
                log_config=None,
                access_log=False,
                server_header=False,
                timeout_keep_alive=KEEP,
                timeout_graceful_shutdown=GRACE,
                ssl_context_factory=(lambda config, default: context) if context else None,
            )
        )

    @contextmanager
    def capture_signals(self) -> Iterator[None]:
        yield  # signals are for the gateway
