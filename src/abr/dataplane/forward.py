"""Forwarding of A2A requests (Sections 3.19, 3.20 and 3.22).

The first gateway chooses who does the work. It writes the announced name into the URL and the
origin into ABRP-Origin, and every later gateway only looks for the best way to that origin. So
the first gateway always knows which domain may have done a request.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from hashlib import sha256
from typing import Literal, Protocol

from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.types import Receive, Scope, Send

from abr.core.rib import Events, RoutingCore
from abr.dataplane import cards, rpc
from abr.dataplane.errors import Code, Failed, jsonrpc_error
from abr.dataplane.exchange import Exchange, Gone, Lost, NotSent, TooLate, Wire
from abr.dataplane.notes import Notes
from abr.dataplane.owners import Owners
from abr.names import Capability, NameSyntaxError, check_domain
from abr.wire.messages import MAX_HOPS

START_LIMIT = 10.0  # seconds from the moment the first gateway receives a request
WAITS = (0.05, 0.1, 0.2)  # seconds between the attempts of the first gateway
CARD_WAITS = (0.1, 0.1, 0.1)  # the agent may just have changed its card
BLOCK = 5.0  # seconds without a neighbor that did not take a connection
MAX_BODY = 1024 * 1024  # octets

PASSED_ON = (b"content-type", b"accept", b"a2a-version", b"a2a-extensions", b"traceparent")
PASSED_BACK = ("content-type", "cache-control", "a2a-extensions", "abrp-served-by")

# Errors of a gateway after which another attempt can help. Nothing was done
TRY_AGAIN = (Code.NO_ROUTE, Code.NEXT_HOP_UNREACHABLE, Code.LOOP_DETECTED)

# Cards are fetched with a plain GET, so their errors are HTTP's. All others are 502
_CARD_STATUS: dict[int, int] = {
    Code.INVALID_REQUEST: 400,
    Code.NOT_PERMITTED: 403,
    Code.NO_ROUTE: 404,
    Code.LOOP_DETECTED: 508,
}

type Side = Literal["lan", "wan"]


class Agent(Protocol):
    """An agent of our own domain, as its monitor sees it."""

    url: str
    up: bool
    card: bytes  # of the last good probe

    def failed_now(self, why: str) -> None: ...


@dataclass(frozen=True, slots=True)
class Hop:
    """Where a request goes next: to the gateway of a neighbor, or to our own agent."""

    name: Capability  # as the origin announces it
    origin: str
    via: str
    url: str
    safe: bool
    card_digest: bytes
    agent: Agent | None = None


@dataclass(slots=True)
class Asked:
    """One request as this gateway understands it."""

    who: str  # lan/<client> at the first gateway, wan/<first domain> at the others
    name: Capability  # in the URL
    wanted: Capability  # by the client, it can be more specific
    via: tuple[str, ...]  # the gateways before us
    origin: str | None  # None at the first gateway, which chooses it
    start_by: int | None  # milliseconds since 1970
    headers: list[tuple[bytes, bytes]]  # those that are passed on
    tried: list[str]  # the domains we turned to
    id: object = None
    body: bytes = b""
    call: rpc.Call = rpc.Call("")
    notes: Notes | None = None  # only at the first and at the origin gateway


def catalog(core: RoutingCore) -> dict[str, object]:
    """Every capability with a route now, as JSON."""
    return {"capabilities": [{"name": str(name), "safe": safe} for name, safe in core.catalog()]}


class Forwarder:
    def __init__(
        self,
        core: RoutingCore,
        wire: Wire,
        owners: Owners,
        agents: Mapping[Capability, Agent],
        events: Events,
        clock: Callable[[], float],
        base_url: str,  # of our LAN side
        start_limit: float = START_LIMIT,
    ) -> None:
        self._core = core
        self._domain = core.config.domain
        self._wire = wire
        self._owners = owners
        self._agents = agents
        self._events = events
        self._clock = clock
        self._base_url = base_url
        self._start_limit = start_limit

    async def handle(self, request: Request, side: Side) -> Response:
        """A POST to /cap on the LAN side or to /fwd on the WAN side."""
        received = self._clock()
        try:
            body = await _body(request)
        except ClientDisconnect:
            return Response(status_code=400)  # nobody reads it, the client has hung up
        if body is None:
            return Response("the request has more than 1 MiB\n", 413)
        capability, id = request.path_params["name"], None
        tried: list[str] = []
        try:
            fields = rpc.parse(body)
            id = fields.get("id")
            asked = self._read(request, side, received, tried)
            asked.id, asked.body, asked.call = id, body, rpc.read_call(fields)
            return await (self._first(asked) if side == "lan" else self._later(asked))
        except Failed as failed:
            self._log(_name(failed.code), capability, tried)
            if failed.answer:
                return failed.answer
            error = self._error(id, failed, capability, tried)
            return Response(json.dumps(error), headers=_JSON)

    async def card(self, request: Request, side: Side) -> Response:
        """The card below the URL of a capability."""
        tried: list[str] = []
        try:
            asked = self._read(request, side, self._clock(), tried)
            if side == "lan":
                return _for_client(await self._checked_card(asked), request)
            return Response(await self._raw_card(asked, self._pinned(asked)), headers=_JSON)
        except Failed as failed:
            status = _CARD_STATUS.get(failed.code, 502)
            reason = _name(failed.code if status != 502 else Code.NEXT_HOP_UNREACHABLE)
        except ValueError:
            status, reason = 502, "CARD_DIGEST_MISMATCH"
        self._log(reason, request.path_params["name"], tried)
        return JSONResponse({"error": reason, "gateway": self._domain}, status)

    def catalog(self, request: Request) -> Response:
        """What our own clients can reach now."""
        try:
            self._client(request)
        except Failed:
            return Response(status_code=403)
        return JSONResponse(catalog(self._core))

    # Who asks, and for what

    def _read(self, request: Request, side: Side, received: float, tried: list[str]) -> Asked:
        """The URL, the certificate and the headers (Section 3.19)."""
        lan = side == "lan"
        via = () if lan else self._passed(request)
        who = self._client(request) if lan else f"wan/{via[0]}"
        start_by = _start_by(request)
        origin = None
        try:
            name = wanted = Capability.parse(request.path_params["name"])
        except NameSyntaxError:
            raise Failed(Code.NO_ROUTE, "the URL holds no capability") from None
        if lan:
            limit = int((received + self._start_limit) * 1000)
            start_by = limit if start_by is None else min(limit, start_by)
        else:
            try:
                origin = check_domain(_one(request, "abrp-origin"))
                wanted = Capability.parse(_one(request, "abrp-requested"))
            except NameSyntaxError:
                why = "abrp-origin or abrp-requested is not a name"
                raise Failed(Code.INVALID_REQUEST, why) from None
            if not name.covers(wanted):
                raise Failed(Code.NOT_PERMITTED, f"{name} does not cover {wanted}")
        headers = [(key, value) for key, value in request.headers.raw if key in PASSED_ON]
        return Asked(who, name, wanted, via, origin, start_by, headers, tried)

    def _client(self, request: Request) -> str:
        """Our own clients have a certificate for <client>.<our domain>."""
        client, _, domain = (request.state.peer or "").partition(".")
        if not client or domain != self._domain:
            raise Failed(Code.NOT_PERMITTED, "this side is for clients of this domain")
        return f"lan/{client}"

    def _passed(self, request: Request) -> tuple[str, ...]:
        """The domains before us. The last one has to be the neighbor that calls."""
        kind, _, neighbor = (request.state.peer or "").partition(".")
        if kind != "gw" or neighbor not in self._core.config.neighbors:
            raise Failed(Code.NOT_PERMITTED, "this side is for the gateways of our neighbors")
        via = [entry.strip() for entry in ",".join(request.headers.getlist("abrp-via")).split(",")]
        try:
            passed = tuple(map(check_domain, via))
        except NameSyntaxError:
            raise Failed(Code.NOT_PERMITTED, "abrp-via holds something else than domains") from None
        if passed[-1] != neighbor:
            raise Failed(Code.NOT_PERMITTED, "abrp-via has to end with the domain that calls")
        if self._domain in passed or len(passed) >= MAX_HOPS:
            raise Failed(Code.LOOP_DETECTED)
        return passed

    # Where it goes

    def _look(self, name: Capability, origin: str | None = None) -> Hop | None:
        """The best way now, or the best one that leads to this origin."""
        best = self._core.best_to(name, origin) if origin else self._core.best_for(name)
        if best:
            name = best.route.capability
            if best.via != self._domain:
                url, digest = f"https://gw.{best.via}/fwd/{name}", best.route.origin.card_digest
                return Hop(name, best.origin, best.via, url, best.safe, digest)
        elif origin != self._domain or name not in self._agents or not self._agents[name].up:
            return None
        # Without a route the agent is only drained. What is meant for it still arrives (3.16)
        agent = self._agents[name]
        digest = sha256(agent.card).digest()
        safe = best is not None and best.safe
        return Hop(name, self._domain, self._domain, agent.url, safe, digest, agent)

    def _pinned(self, asked: Asked) -> Hop:
        """The way to the origin that the first gateway chose, if our neighbor may use it."""
        hop = self._look(asked.name, asked.origin)
        if hop and self._core.open_to(asked.via[-1], hop.name, hop.via):
            return hop
        raise Failed(Code.NO_ROUTE)

    async def _later(self, asked: Asked) -> Response:
        """Every gateway but the first makes one attempt, or delays would multiply."""
        if asked.origin == self._domain:
            asked.notes = Notes(self._owners, self._events, asked.call, asked.who, asked.name)
        hop = self._pinned(asked)
        try:
            return await self._send(asked, hop)
        except Failed as failed:
            if asked.notes and failed.code != Code.OUTCOME_UNKNOWN:
                asked.notes.drop()
            raise

    async def _first(self, asked: Asked) -> Response:
        """Up to four attempts (Section 3.20)."""
        asked.notes = notes = Notes(self._owners, self._events, asked.call, asked.who, asked.name)
        failure = Failed(Code.NO_ROUTE)
        lost: Hop | None = None  # where the request may have been done
        for wait in (*WAITS, 0):
            owner = notes.owner()
            hop = self._look(owner.name, owner.origin) if owner else self._look(asked.name)
            if hop:  # if not, that says less than what failed before
                if lost:
                    again = {"first": lost.origin, "then": hop.origin}
                    self._events.write("asked_again", capability=asked.wanted, **again)
                try:
                    return await self._send(asked, hop)
                except Failed as failed:
                    failure = failed
                if failure.code == Code.OUTCOME_UNKNOWN:
                    lost = hop
                    if not hop.safe:
                        break
                elif failure.code not in TRY_AGAIN:
                    break
                elif not failure.answer:
                    continue  # no connection, so another way is the best one already
            await asyncio.sleep(wait)
        if lost:
            with suppress(Failed):  # it is in the log. The client has to learn what is open
                notes.write(lost.origin, lost.name)  # a later attempt may have moved the entry
            raise failure if failure.code == Code.OUTCOME_UNKNOWN else Failed(Code.OUTCOME_UNKNOWN)
        if failure.code in Code:  # a code we do not know may mean anything
            notes.drop()
        if owner and failure.code in TRY_AGAIN:
            raise Failed(Code.TASK_OWNER_UNREACHABLE)
        raise failure

    # One attempt

    async def _send(self, asked: Asked, hop: Hop) -> Response:
        """Returns what the agent answered. Everything else is raised."""
        asked.tried.append(hop.via)
        if asked.notes:
            asked.notes.write(hop.origin, hop.name)
        exchange, start, events = await self._exchange("POST", hop.url, asked, hop)
        headers = {key: exchange.headers[key] for key in PASSED_BACK if key in exchange.headers}
        if hop.agent:
            headers["abrp-served-by"] = self._domain
        if events and start:
            return _Stream(exchange, self._events_of(asked, hop, start, events), headers)
        try:
            answer = rpc.read_answer(start)
        except ValueError as error:
            self._events.write("next_hop_failed", to=exchange.host, error=f"no answer: {error}")
            raise Failed(Code.OUTCOME_UNKNOWN) from None
        if answer.get("error") and "abrp-served-by" not in headers:  # of the next gateway itself
            raise Failed(answer["error"]["code"], "", Response(start, exchange.status, headers))
        if asked.notes and asked.call.method == "ListTasks":
            if asked.notes.sort_out(hop.origin, hop.name, answer.get("result")):
                start = json.dumps(answer).encode()
        elif asked.notes:
            asked.notes.learn(hop.origin, hop.name, answer.get("result"))
        return Response(start, exchange.status, headers)

    async def _exchange(
        self, method: str, url: str, asked: Asked, hop: Hop
    ) -> tuple[Exchange, bytes, AsyncIterator[bytes] | None]:
        """The answer with its whole body, or with the first event of a stream and the others."""
        headers = [
            *asked.headers,
            (b"abrp-via", ", ".join((*asked.via, self._domain)).encode()),
            (b"abrp-requested", str(asked.wanted).encode()),
            (b"abrp-origin", hop.origin.encode()),
        ]
        if asked.start_by is not None:
            headers.append((b"abrp-start-by", str(asked.start_by).encode()))
        try:
            exchange = await self._wire.send(method, url, headers, asked.body, asked.start_by)
            kind = exchange.headers.get("content-type", "").lower()
            if asked.call.method in rpc.STREAMS and kind.startswith("text/event-stream"):
                events = exchange.events()
                return exchange, await anext(events, b""), events
            return exchange, await exchange.read(), None
        except TooLate:
            raise Failed(Code.TOO_LATE) from None
        except (NotSent, Lost) as error:
            self._events.write("next_hop_failed", to=url.split("/")[2], error=str(error))
            if isinstance(error, Lost):
                raise Failed(Code.OUTCOME_UNKNOWN) from None
            if hop.agent:
                hop.agent.failed_now(str(error))
            elif not isinstance(error, Gone):
                self._core.block(hop.via, BLOCK)
            raise Failed(Code.NEXT_HOP_UNREACHABLE) from None

    async def _events_of(
        self, asked: Asked, hop: Hop, event: bytes, events: AsyncIterator[bytes]
    ) -> AsyncIterator[bytes]:
        """The stream as it comes, and one event more if it breaks."""
        noted = asked.notes is None
        try:
            while event:
                if asked.notes and not noted and (answer := rpc.read_event(event)):
                    asked.notes.learn(hop.origin, hop.name, answer.get("result"))
                    noted = any(kind == "task" for kind, _ in rpc.ids(answer.get("result")))
                yield event
                event = await anext(events, b"")
        except Lost as error:
            self._events.write("next_hop_failed", to=hop.url.split("/")[2], error=str(error))
            failed, capability = Failed(Code.OUTCOME_UNKNOWN), str(asked.name)
            self._log(_name(failed.code), capability, asked.tried)
            last = json.dumps(self._error(asked.id, failed, capability, asked.tried))
            yield f"event: error\r\ndata: {last}\r\n\r\n".encode()

    # Cards

    async def _raw_card(self, asked: Asked, hop: Hop) -> bytes:
        """As the agent sent it."""
        asked.tried.append(hop.via)
        if hop.agent:
            return hop.agent.card
        exchange, card, _ = await self._exchange("GET", hop.url + cards.PATH, asked, hop)
        if exchange.status != 200:
            raise Failed(Code.NO_ROUTE if exchange.status == 404 else Code.NEXT_HOP_UNREACHABLE)
        return card

    async def _checked_card(self, asked: Asked) -> bytes:
        """A copy for our client. Raises ValueError if no card has the digest its origin signed."""
        failure: Exception = Failed(Code.NO_ROUTE)
        for wait in (*CARD_WAITS, 0):
            if hop := self._look(asked.name):
                try:
                    raw = await self._raw_card(asked, hop)
                    if sha256(raw).digest() != hop.card_digest:
                        raise ValueError("another digest than the signed one")
                    return cards.client_card(raw, asked.name, self._base_url)
                except (Failed, ValueError) as error:
                    failure = error
            await asyncio.sleep(wait)
        raise failure

    # What went wrong

    def _log(self, reason: str, capability: str, tried: list[str]) -> None:
        via = tried[-1] if tried else None
        self._events.write("request_failed", reason=reason, capability=capability[:255], via=via)

    def _error(
        self, id: object, failed: Failed, capability: str, tried: list[str]
    ) -> dict[str, object]:
        """Says where it happened and which domains were tried, but not at which addresses."""
        return jsonrpc_error(
            id,
            Code(failed.code),
            failed.why,
            capability=capability[:255],
            gateway=self._domain,
            tried=", ".join(dict.fromkeys(tried)),
        )


class _Stream(StreamingResponse):
    """Closes the connection to the next hop, however the stream to the client ends."""

    def __init__(
        self, exchange: Exchange, events: AsyncIterator[bytes], headers: dict[str, str]
    ) -> None:
        super().__init__(events, exchange.status, headers)
        self._exchange = exchange

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            await self._exchange.close()


_JSON = {"content-type": "application/json"}


def _for_client(card: bytes, request: Request) -> Response:
    tag = f'"{sha256(card).hexdigest()[:32]}"'
    headers = {"cache-control": "max-age=5", "etag": tag}
    if tag in request.headers.get("if-none-match", ""):
        return Response(status_code=304, headers=headers)
    return Response(card, headers=headers | _JSON)


async def _body(request: Request) -> bytes | None:
    """None if it is too long. Reads it to the end anyway, or the client may miss the answer."""
    body = bytearray()
    async for chunk in request.stream():
        if len(body) <= MAX_BODY:
            body += chunk
    return bytes(body) if len(body) <= MAX_BODY else None


def _one(request: Request, header: str) -> str:
    values = request.headers.getlist(header)
    if len(values) != 1:
        raise Failed(Code.INVALID_REQUEST, f"{header} has to be there once")
    return values[0]


def _start_by(request: Request) -> int | None:
    if "abrp-start-by" not in request.headers:
        return None
    value = _one(request, "abrp-start-by")
    if not re.fullmatch("[0-9]{1,15}", value):
        raise Failed(Code.INVALID_REQUEST, "abrp-start-by is no number of milliseconds")
    return int(value)


def _name(code: int) -> str:
    return Code(code).name if code in Code else str(code)
