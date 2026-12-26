"""One gateway: all its parts, wired together as one configuration file says (Section 4.1)."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import ssl
import sys
import time
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import replace
from functools import partial
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit

from abr import VERSION
from abr import config as configs
from abr.admin import admin_app, listen
from abr.config import AT_START, GatewayConfig, Lab, load, parse
from abr.core.checks import CoreConfig, Mode
from abr.core.rib import RoutingCore
from abr.crypto.keys import KeyStore, load_private
from abr.dataplane.exchange import Wire
from abr.dataplane.forward import Forwarder
from abr.dataplane.listeners import Listener, always, lan_app, wan_app
from abr.dataplane.owners import Owners
from abr.discovery import Discovery
from abr.events import EventLog
from abr.health import AgentMonitor
from abr.names import Capability
from abr.pki import log_keys
from abr.session.fsm import SessionConfig
from abr.session.manager import ALPN, ManagerConfig, SessionManager
from abr.transport import ByAddress, Place

HTTP = "http/1.1"
SWEEP = 1.0  # seconds between two looks at everything that can expire


class Gateway:
    def __init__(self, file: Path) -> None:
        """Raises OSError or ValueError if this file is wrong, or one that it names."""
        self._file = file
        self.config = config = load(file, GatewayConfig)
        wan, lan, tls = config.wan, config.lan, config.tls
        session_server, session_client = self._tls(tls.server, ALPN), self._tls(tls.client, ALPN)
        http_server, http_client = self._tls(tls.server, HTTP), self._tls(tls.client, HTTP)
        core_config, keys, self._grants = _core_config(config), _keys(config), _grants(config)
        with ExitStack() as opened:
            # The ports come first: if this gateway runs already, nothing else may be touched
            places = [(str(wan.address), wan.data_port), (str(lan.address), lan.port)]
            self._sockets = [opened.enter_context(socket.create_server(at)) for at in places]
            owners = Owners(config.state_dir / "owners.jsonl")
            self._sockets.append(opened.enter_context(listen(config.admin_socket)))
            opened.callback(config.admin_socket.unlink, missing_ok=True)
            log = sys.stdout
            if config.event_log:
                log = opened.enter_context(config.event_log.open("a"))
            self._opened = opened.pop_all()

        self.events = EventLog(config.domain, log)
        if config.lab:  # nobody else loads the attack tool and the baselines (Section 4.16)
            from abr.lab import baselines

            self.core: RoutingCore = baselines.Core(self.lab, core_config, keys, time, self.events)
            forwarder_kind: type[Forwarder] = baselines.Forwarder
        else:
            self.core = RoutingCore(core_config, keys, time, self.events)
            forwarder_kind = Forwarder
        self._agents = {agent.server_name: Place(*agent.place) for agent in config.agents}
        self._discovery = Discovery(config.neighbors, config.dns, str(wan.address), self.events)
        self._transport = ByAddress(self._place, http_client)
        self._wire = Wire(self._transport, time.time)
        self._boot_id = os.urandom(8)
        self.sessions = SessionManager(
            ManagerConfig(
                address=str(wan.address),
                port=wan.session_port,
                server_context=session_server,
                client_context=session_client,
                neighbors=[self._neighbor(neighbor) for neighbor in config.neighbors],
                find=self._find,
                on_down=lambda domain: self._wire.gone(f"gw.{domain}"),
            ),
            self.core,
            self.events,
        )
        self._monitors = [self._watch(agent) for agent in config.agents]
        self._offers = {
            offer.name: (offer, monitor)
            for agent, monitor in zip(config.agents, self._monitors, strict=True)
            for offer in agent.capabilities
        }
        plain = config.lab is not None and config.lab.plain_lan
        ours = f"http://{lan.address}" if plain else f"https://gw.{config.domain}"
        forwarder = forwarder_kind(
            self.core,
            self._wire,
            owners,
            {name: monitor for name, (_, monitor) in self._offers.items()},
            self.events,
            time.time,
            f"{ours}:{lan.port}",
            config.request_start_limit,
        )
        lan_side = Listener(lan_app(forwarder), http_server)
        if plain:  # the A2A conformance kit has no certificate
            lan_side = Listener(always(f"plain.{config.domain}", lan_app(forwarder)))
        self._listeners = [
            Listener(wan_app(forwarder), http_server),
            lan_side,
            Listener(admin_app(self)),
        ]
        self._drained: set[Capability] = set()
        self._stopping = asyncio.Event()

    async def run(self) -> None:
        """Until `stop` is called. If one part of the gateway fails, it ends with that error."""
        serving = [
            asyncio.create_task(listener.serve([sock]))
            for listener, sock in zip(self._listeners, self._sockets, strict=True)
        ]
        jobs = [self._wait(), self._tick(), self.sessions.run()]
        jobs += [monitor.run() for monitor in self._monitors]
        asking = [neighbor for neighbor in self.config.neighbors if not neighbor.address]
        jobs += [self._discovery.watch(neighbor.domain) for neighbor in asking]
        working = [asyncio.create_task(job) for job in jobs]
        with self._opened:
            try:
                await asyncio.wait([*serving, *working], return_when=asyncio.FIRST_COMPLETED)
            finally:
                # The sessions stay until the requests under way are done, because a neighbor that
                # loses its session gives up everything it still waits for.
                for listener in self._listeners:
                    listener.should_exit = True
                await asyncio.wait(serving)
                for task in working:
                    task.cancel()
                results = await asyncio.gather(*serving, *working, return_exceptions=True)
                await self._transport.aclose()
        for result in results:
            if isinstance(result, Exception):
                raise result

    def stop(self) -> None:
        self._stopping.set()

    # For the operator (Section 4.12)

    def drain(self, name: Capability | None = None) -> list[Capability]:
        """Takes one of our own capabilities back, or all, while the agents go on working."""
        names = self._ours(name)
        self._drained.update(names)
        return self._tell("drain", names)

    def undrain(self, name: Capability | None = None) -> list[Capability]:
        names = self._ours(name)
        self._drained.difference_update(names)
        return self._tell("undrain", names)

    def _ours(self, name: Capability | None) -> list[Capability]:
        if name and name not in self._offers:
            raise LookupError(f"no agent of ours offers {name}")
        return [name] if name else list(self._offers)

    def _tell(self, ev: str, names: list[Capability]) -> list[Capability]:
        self.events.write(ev, capabilities=names)
        for name in names:
            self._announce(name)
        return names

    def reload(self) -> list[Capability]:
        """Follows its file again. Returns the names that have another route now."""
        names = self._follow(load(self._file, GatewayConfig))
        self.events.write("reloaded", capabilities=names)
        return names

    def lab(self) -> Lab:
        """The switches for experiments, as they are now."""
        if not self.config.lab:
            raise LookupError("there is no lab section in the file of this gateway")
        return self.config.lab

    def switch(self, changes: dict[str, object]) -> None:
        """Changes some of them, until the next `reload`."""
        switches = self.lab().model_dump(mode="json") | changes
        lab = parse(json.dumps(switches).encode(), Lab)
        self._follow(self.config.model_copy(update={"lab": lab}))
        self.events.write("switched", **changes)

    def _follow(self, new: GatewayConfig) -> list[Capability]:
        """Lists, preferences, trust files, grants, our signing key and lab switches, all of them
        or nothing. Returns the names that have another route now.
        """
        fixed, wanted = _fixed(self.config), _fixed(new)
        if changed := [key for key in fixed if fixed[key] != wanted[key]]:
            raise ValueError(f"only a restart can change: {', '.join(changed)}")
        core_config, keys, grants = _core_config(new), _keys(new), _grants(new)
        before = self._choice()
        self.config, self._grants = new, grants
        self.core.reconfigure(core_config, keys)
        for name in self._offers:
            self._announce(name)
        after = self._choice()
        return [name for name in before | after if before.get(name) != after.get(name)]

    def _choice(self) -> dict[Capability, tuple[str, list[str]]]:
        found = self.core.candidates()
        return {
            one.route.capability: (one.via, [hop.domain for hop in one.route.path])
            for one in found
            if one.best
        }

    # The parts at work

    async def _wait(self) -> None:
        await self.sessions.listening.wait()
        self.events.write("started", boot_id=self._boot_id.hex())
        await self._stopping.wait()

    async def _tick(self) -> None:
        while True:
            self.core.tick()
            await asyncio.sleep(SWEEP)

    async def _find(self, domain: str) -> tuple[str, int]:
        return (await self._discovery.find(domain)).session

    async def _place(self, host: str) -> Place:
        """Where a host is that we send requests to: one of our agents, or a neighbor's gateway."""
        if host in self._agents:
            return self._agents[host]
        address, port = await self._discovery.data(host.removeprefix("gw."))
        return Place(address, port, str(self.config.wan.address))

    def _neighbor(self, neighbor: configs.Neighbor) -> SessionConfig:
        return SessionConfig(
            domain=self.config.domain,
            neighbor=neighbor.domain,
            role=neighbor.policy.role,
            boot_id=self._boot_id,
            software=f"abr/{VERSION}",
            hold_time=self.config.hold_time,
            max_routes=neighbor.max_routes,
        )

    def _tls(self, build: Callable[[str], ssl.SSLContext], alpn: str) -> ssl.SSLContext:
        context, lab = build(alpn), self.config.lab
        if lab and lab.tls_key_log:
            log_keys(context, lab.tls_key_log)
        return context

    # Our own agents

    def _watch(self, agent: configs.Agent) -> AgentMonitor:
        url = urlsplit(agent.url)._replace(netloc=agent.server_name).geturl()
        changed = partial(self._agent_changed, agent)
        return AgentMonitor(
            url, self._wire, partial(changed, "agent_up"), partial(changed, "agent_down")
        )

    def _agent_changed(self, agent: configs.Agent, ev: str, why: str) -> None:
        self.events.write(ev, agent=agent.name, why=why)
        for offer in agent.capabilities:
            self._announce(offer.name)

    def _announce(self, name: Capability) -> None:
        """Announce it or take it back, as it has to be now."""
        offer, monitor = self._offers[name]
        if monitor.up and name not in self._drained:
            digest = sha256(monitor.card).digest()
            self.core.local_up(name, self._grants[name], offer.safe, digest)
        else:
            self.core.local_down(name)


def _fixed(config: GatewayConfig) -> dict[str, object]:
    """Everything that `reload` cannot change."""
    every = "__all__"
    return config.model_dump(
        exclude={
            "domain_key": True,
            "trust": True,
            "neighbors": {every: {"imports", "exports", "prefer"}},
            "agents": {every: {"capabilities": {every: {"grant"}}}},
            "lab": Lab.model_fields.keys() - AT_START,
        }
    )


def _core_config(config: GatewayConfig) -> CoreConfig:
    lab = config.lab
    neighbors = {neighbor.domain: neighbor.policy for neighbor in config.neighbors}
    for domain, imports in (lab.imports if lab else {}).items():
        if domain not in neighbors:
            raise ValueError(f"lab.imports: {domain} is no neighbor")
        neighbors[domain] = replace(neighbors[domain], imports=imports)
    return CoreConfig(
        domain=config.domain,
        private=load_private(config.domain_key),
        neighbors=neighbors,
        lifetime=config.route_lifetime,
        mode=lab.mode if lab else Mode.PATH,
        leak_check=lab.leak_check if lab else True,
    )


def _keys(config: GatewayConfig) -> KeyStore:
    return KeyStore.load(config.trust.domains, config.trust.anchors)


def _grants(config: GatewayConfig) -> dict[Capability, bytes]:
    return {
        offer.name: offer.grant.read_bytes()
        for agent in config.agents
        for offer in agent.capabilities
    }
