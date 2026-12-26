"""The admin API (Section 4.12): HTTP with JSON on a unix socket."""

from __future__ import annotations

import json
import os
import socket
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from abr.config import Name, OfferName, Section, parse
from abr.core.checks import outcomes
from abr.core.rib import Candidate
from abr.crypto import grant
from abr.dataplane.forward import catalog
from abr.names import Capability
from abr.wire.messages import Direction

if TYPE_CHECKING:
    from abr.gateway import Gateway

type Json = dict[str, object]
type Handler = Callable[[Gateway, str, bytes], Json]  # the rest of the path, and the body


class Which(Section):
    capability: OfferName | None = None  # none means all of ours


class Session(Section):
    domain: Name
    action: Literal["shut", "open"]


def listen(path: Path) -> socket.socket:
    """Only our own user can open this socket, from its first moment on."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_socket():
        with socket.socket(socket.AF_UNIX) as there:
            if there.connect_ex(str(path)) == 0:
                raise OSError(f"another gateway answers at {path}")
        path.unlink()  # it belonged to a gateway that was killed
    listening = socket.socket(socket.AF_UNIX)
    before = os.umask(0o177)
    try:
        listening.bind(str(path))
    except OSError:
        listening.close()
        raise
    finally:
        os.umask(before)
    return listening


def admin_app(gateway: Gateway) -> Starlette:
    def on(handler: Handler) -> Callable[[Request], Awaitable[Response]]:
        async def endpoint(request: Request) -> Response:
            name, body = request.path_params.get("name", ""), await request.body()
            try:
                return JSONResponse(handler(gateway, name, body))
            except LookupError as error:
                return JSONResponse({"error": str(error)}, 404)
            except (ValueError, OSError) as error:
                return JSONResponse({"error": str(error)}, 400)

        return endpoint

    return Starlette(
        routes=[
            Route(path, on(handler), methods=[method])
            for method, handlers in (("GET", _GET), ("POST", _POST))
            for path, handler in handlers.items()
        ]
    )


# What it shows


def _summary(gateway: Gateway, name: str, body: bytes) -> Json:
    routes = Counter((one.via, one.refused is None) for one in gateway.core.candidates())
    return {
        "domain": gateway.config.domain,
        "neighbors": [
            {
                "domain": domain,
                "local_role": policy.role.name.lower(),
                "state": status.state.value,
                "seconds": status.seconds,
                "received": status.received,
                "sent": status.sent,
                "accepted": routes[domain, True],
                "refused": routes[domain, False],
            }
            for domain, policy in gateway.core.config.neighbors.items()
            for status in [gateway.sessions.status(domain)]
        ],
        "lab": gateway.config.lab.changed() if gateway.config.lab else {},
    }


def _routes(gateway: Gateway, name: str, body: bytes) -> Json:
    return {"routes": [_route(one) for one in gateway.core.candidates()]}


def _one_route(gateway: Gateway, name: str, body: bytes) -> Json:
    wanted = Capability.parse(name)
    found = [one for one in gateway.core.candidates() if one.route.capability == wanted]
    if not found:
        raise LookupError(f"no route for {wanted}")
    return {"routes": [_route(one) | _details(gateway, one) for one in found]}


def _catalog(gateway: Gateway, name: str, body: bytes) -> Json:
    return catalog(gateway.core)


def _lab(gateway: Gateway, name: str, body: bytes) -> Json:
    return gateway.lab().model_dump(mode="json")


def _route(one: Candidate) -> Json:
    reason, who = one.refused or (None, None)
    return {
        "capability": str(one.route.capability),
        "via": one.via,
        "path": [hop.domain for hop in one.route.path],  # the origin first, as in the event log
        "preference": one.preference,
        "safe": one.route.origin.safe,
        "age": time.time() - one.route.origin.issued / 1000,
        "best": one.best,
        "blocked": one.blocked,
        "reason": reason,
        "who": who or None,
    }


def _details(gateway: Gateway, one: Candidate) -> Json:
    route = one.route
    try:
        shown = grant.parse(route.grant)
        granted = asdict(shown) | {"key_id": shown.key_id.hex()}
    except ValueError:
        granted = None
    reason = one.refused[0] if one.refused else None
    return {
        "directions": [Direction(hop.direction).name.lower() for hop in route.path],
        "lifetime": route.origin.lifetime,
        "card_digest": route.origin.card_digest.hex(),
        "grant": granted,
        "checks": outcomes(reason, gateway.core.config) if route.path else {},
    }


# What it changes


def _drain(gateway: Gateway, name: str, body: bytes) -> Json:
    return _names(gateway.drain(parse(body, Which).capability))


def _undrain(gateway: Gateway, name: str, body: bytes) -> Json:
    return _names(gateway.undrain(parse(body, Which).capability))


def _neighbor(gateway: Gateway, name: str, body: bytes) -> Json:
    asked, sessions = parse(body, Session), gateway.sessions
    if asked.domain not in gateway.core.config.neighbors:
        raise LookupError(f"{asked.domain} is no neighbor")
    if asked.action == "shut":
        sessions.shut(asked.domain)
    else:
        sessions.open(asked.domain)
    return {"state": sessions.state(asked.domain).value}


def _reload(gateway: Gateway, name: str, body: bytes) -> Json:
    return _names(gateway.reload())


def _switch(gateway: Gateway, name: str, body: bytes) -> Json:
    changes = json.loads(body)
    if not isinstance(changes, dict):
        raise ValueError("expected an object with the switches to change")
    gateway.switch(changes)
    return _lab(gateway, name, body)


def _names(capabilities: list[Capability]) -> Json:
    return {"capabilities": [str(name) for name in capabilities]}


_GET: dict[str, Handler] = {
    "/summary": _summary,
    "/routes": _routes,
    "/route/{name:path}": _one_route,
    "/catalog": _catalog,
    "/lab": _lab,
}
_POST: dict[str, Handler] = {
    "/drain": _drain,
    "/undrain": _undrain,
    "/neighbor": _neighbor,
    "/reload": _reload,
    "/lab": _switch,
}
