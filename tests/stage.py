"""The forwarder of one gateway, between real routing cores and next hops made by hand."""

import asyncio
import json
import socket
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from hops import Hop, http, transport
from network import EAST, HUB, LAB, NOC, WEST, Log, Network, offer
from sessions import address, context

from abr.dataplane.exchange import Wire
from abr.dataplane.forward import Forwarder
from abr.dataplane.listeners import Listener, lan_app, wan_app
from abr.dataplane.owners import Owners
from abr.names import Capability
from abr.pki import client_context, server_context
from abr.transport import ByAddress, Place

APPLY = Capability.parse("netops.example/change.apply")
DIAG = Capability.parse("netops.example/diag.path")
LOOKUP = Capability.parse("secops.example/ioc.lookup")
OFFERS = {EAST: [APPLY], WEST: [APPLY, DIAG], HUB: [DIAG, LOOKUP]}  # Section 4.5
CARD = json.dumps({"name": "agent", "capabilities": {}}).encode()


def network():
    """The lab, with every route in place."""
    net = Network(LAB)
    net.connect()
    for domain, names in OFFERS.items():
        for name in names:
            offer(net[domain], domain, name, safe=name != APPLY)
    net.settle()
    return net


class Agent:
    """What the forwarder sees of an agent of its own domain."""

    def __init__(self, stage, name, safe):
        self.host = f"agent.{stage.domain}"
        self.url = f"https://{self.host}/"
        self.up, self.card, self.stage, self.name, self.failures = True, CARD, stage, name, []
        offer(stage.core, stage.domain, name, safe=safe)

    def failed_now(self, why):
        self.failures.append(why)
        self.down()

    def down(self):
        self.up = False
        self.stage.core.local_down(self.name)


class Stage:
    def __init__(self, certificates, folder: Path, domain=NOC, net=None, kind=Forwarder):
        self.certificates, self.domain, self.file = certificates, domain, folder / "owners.jsonl"
        self.net = net or network()
        self.core, self.log = self.net[domain], Log()
        self.clock = self.net.clock
        self.agents, self.kind = {}, kind
        self.transport = transport(certificates, domain)
        self.wire = Wire(self.transport, self.clock.time)
        self.restart()

    def restart(self):
        self.owners = Owners(self.file)
        self.forwarder = self.kind(
            self.core,
            self.wire,
            self.owners,
            self.agents,
            self.log,
            self.clock.time,
            f"https://gw.{self.domain}:8443",
        )

    def agent(self, name=APPLY, safe=False):
        self.agents[name] = Agent(self, name, safe)
        return self.agents[name]

    def hop(self, domain, answer, **options):
        """The gateway of a neighbor."""
        return Hop(self.certificates, domain, answer, **options)

    def own_agent(self, answer):
        return Hop(self.certificates, self.domain, answer, port=9443, name=f"agent.{self.domain}")

    async def _ask(self, app, peer, verb, path, headers, content):
        async def with_peer(scope, receive, send):
            await app({**scope, "state": {"peer": peer}}, receive, send)

        where = httpx.ASGITransport(with_peer, raise_app_exceptions=True)
        async with httpx.AsyncClient(transport=where, base_url="https://gw") as client:
            return await client.request(verb, path, headers=headers, content=content)

    async def lan(self, peer, content, name=APPLY, **headers):
        headers = named({"content_type": "application/json"} | headers)
        app = lan_app(self.forwarder)
        return await self._ask(app, peer, "POST", f"/cap/{name}", headers, content)

    async def client(self, method, params, name=APPLY, *, who="noc-ops", **headers):
        """A request of one of our own clients."""
        return await self.lan(f"{who}.{self.domain}", rpc(method, params), name, **headers)

    async def wan(self, peer, content, name=APPLY, **headers):
        app = wan_app(self.forwarder)
        return await self._ask(app, peer, "POST", f"/fwd/{name}", named(headers), content)

    async def neighbor(self, domain, method, params, name=APPLY, **headers):
        """A request that a neighbor passes on. A header that is None is left out."""
        values = {
            "abrp_via": domain,
            "abrp_requested": str(name),
            "abrp_origin": self.domain,
            "abrp_start_by": str(int(self.clock.time() * 1000) + 10_000),
        } | headers
        there = {key: value for key, value in values.items() if value is not None}
        return await self.wan(f"gw.{domain}", rpc(method, params), name, **there)

    @asynccontextmanager
    async def listening(self, who="noc-ops", ca="ca"):
        """The real HTTPS listener for our own clients, and one of them."""
        tls = context(server_context, self.certificates, self.domain, "http/1.1")
        listener = Listener(lan_app(self.forwarder), tls)
        with socket.create_server((address(self.domain), 0)) as sock:
            place = sock.getsockname()
            serving = asyncio.create_task(listener.serve([sock]))
            tls = context(client_context, self.certificates, f"{who}.{self.domain}", "http/1.1", ca)

            async def find(name):
                return Place(*place)

            transport = ByAddress(find, tls)
            url = f"https://gw.{self.domain}"
            async with httpx.AsyncClient(transport=transport, base_url=url) as client:
                client.listener, client.place = listener, place
                yield client
            listener.should_exit = True
            await serving

    async def get(self, side, path, peer, **headers):
        app = lan_app(self.forwarder) if side == "lan" else wan_app(self.forwarder)
        return await self._ask(app, peer, "GET", path, named(headers), None)


@asynccontextmanager
async def on(*things):
    """Several things at once, for as long as the block lasts."""
    for thing in things:
        await thing.__aenter__()
    try:
        yield
    finally:
        for thing in things:
            await thing.__aexit__(None, None, None)


def named(headers):
    """Keywords as headers. A list gives one header more than once."""
    return [
        (name.replace("_", "-"), value)
        for name, values in headers.items()
        for value in (values if isinstance(values, list) else [values])
    ]


def rpc(method, params, id=1):
    return json.dumps({"jsonrpc": "2.0", "id": id, "method": method, "params": params}).encode()


def message(text="hello", **ids):
    parts = [{"text": text}]
    return {"message": {"messageId": "m-1", "role": "ROLE_USER", "parts": parts, **ids}}


def task(task="t-1", context="c-1", state="TASK_STATE_COMPLETED"):
    """As the SDK's server sends it."""
    parts = [{"text": "done"}]
    return {
        "id": task,
        "contextId": context,
        "status": {"state": state, "timestamp": "2026-12-26T10:00:00.000000Z"},
        "artifacts": [{"artifactId": "a-1", "parts": parts}],
    }


def done(*args, by=EAST, **kwargs):
    """The answer to SendMessage, as the next gateway passes it on."""
    return answered({"task": task(*args, **kwargs)}, by=by)


def answered(result, by=EAST):
    return http({"result": result, "id": 1, "jsonrpc": "2.0"}, **served(by))


def failed(code, by=None):
    """An error: of the agent of a domain, or of the next gateway itself."""
    return http(
        {
            "error": {"code": int(code), "message": "x", "data": ["of the next gateway"]},
            "id": 1,
            "jsonrpc": "2.0",
        },
        **served(by),
    )


def served(by):
    return {"abrp_served_by": by} if by else {}


def error_of(response):
    """The code of a JSON-RPC error, whoever answered it."""
    assert response.status_code == 200, response.text
    return response.json()["error"]["code"]
