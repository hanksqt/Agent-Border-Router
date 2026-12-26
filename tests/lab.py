"""Whole domains on loopback, made from the same files as real ones (Phase 6, step 11)."""

import asyncio
import base64
import json
import os
import sys
import time
from pathlib import Path

import httpx
import yaml
from network import LAB, OWNERS
from sessions import EAST, HOST, HUB, NOC, NUMBER, WEST, address, context, until
from vectors import PRIVATE

from abr import jsonl
from abr.agent.server import LabAgent
from abr.config import AgentConfig, load
from abr.crypto import keys
from abr.crypto.grant import Grant, issue
from abr.gateway import Gateway
from abr.names import Capability
from abr.pki import client_context
from abr.transport import ByAddress, Place

ABR = Path(sys.executable).with_name("abr")
APPLY, DIAG = "netops.example/change.apply", "netops.example/diag.path"
LOOKUP = "secops.example/ioc.lookup"
OFFERS = {EAST: {APPLY: False}, WEST: {APPLY: False, DIAG: True}, HUB: {DIAG: True, LOOKUP: True}}


def lan(domain):
    """The other side of its gateway. The WAN side is address(domain)."""
    return f"127.{NUMBER[domain] + 1}.{HOST}"


def host(domain):
    """Its agent, or its client."""
    return f"127.{NUMBER[domain] + 2}.{HOST}"


class Lab:
    """These domains with their links of Section 4.3. `async with` starts them all."""

    def __init__(self, folder: Path, certificates: Path, *domains):
        self.folder, self.certificates, self.domains = folder, certificates, domains
        self.running = {}  # by the name of the process: the service and its task
        write(folder / "domains.yaml", {d: [_public(PRIVATE[d])] for d in NUMBER})
        write(folder / "anchors.yaml", {name: [_public(key)] for name, key in OWNERS.items()})
        for domain in domains:
            (folder / domain).mkdir()
            keys.save_private(folder / domain / "domain.key", PRIVATE[domain])
            write(self.file(domain), self._gateway(domain))
            write(self.file(domain, "agent"), self._agent(domain))
            write(self.file(domain, "client"), self._client(domain))

    def file(self, domain, kind="gateway"):
        return self.folder / domain / f"{kind}.yaml"

    def change(self, domain, **changes):
        """Other values for keys at the top of its gateway.yaml."""
        write(self.file(domain), yaml.safe_load(self.file(domain).read_text()) | changes)

    def _tls(self, name):
        own = self.certificates / "ca" / name
        return {"certificate": own / "cert.pem", "key": own / "key.pem", "ca": own / "ca.pem"}

    def grant(self, domain, name, serial=1):
        """Writes a grant, and says where."""
        name, now = Capability.parse(name), int(time.time())
        file = self.folder / domain / f"{name.name}.grant"
        limits = (now - 60, now + 3600)
        grant = Grant(serial, *limits, name.namespace, name.name, 1, domain)
        file.write_bytes(issue(OWNERS[name.namespace], grant))
        return file

    def new_key(self, domain):
        """Another signing key for this domain, next to the old one in the trust file. Its ID."""
        private, own = keys.new_key(), self.folder / domain
        keys.save_private(own / "new.key", private)
        trusted = {d: [_public(PRIVATE[d])] for d in NUMBER}
        trusted[domain].append(_public(private))
        write(self.folder / "domains.yaml", trusted)
        self.change(domain, domain_key=str(own / "new.key"))
        return keys.key_id(keys.public_bytes(private))

    def key_ids(self, domain, name):
        """Which key signed each hop of the best route."""
        best = self.gateway(domain).core.best_exact(Capability.parse(name))
        return {hop.domain: hop.key_id for hop in best.route.path}

    def _gateway(self, domain):
        own = self.folder / domain
        roles = LAB[domain].items()
        agent = {
            "name": f"agent-{domain.partition('.')[0]}",
            "url": f"https://{host(domain)}:9443/",
            "server_name": f"agent.{domain}",
            "capabilities": [
                {"name": name, "grant": self.grant(domain, name), "safe": safe}
                for name, safe in OFFERS.get(domain, {}).items()
            ],
        }
        return {
            "domain": domain,
            "wan": {"address": address(domain)},
            "lan": {"address": lan(domain)},
            "tls": self._tls(domain),
            "domain_key": own / "domain.key",
            "trust": {
                "anchors": self.folder / "anchors.yaml",
                "domains": self.folder / "domains.yaml",
            },
            "neighbors": [
                {
                    "domain": other,
                    "local_role": role.name.lower(),
                    "import": ["*"],
                    "export": ["*"],
                    "address": address(other),
                }
                for other, role in roles
                if other in self.domains
            ],
            "agents": [agent] if domain in OFFERS else [],
            "state_dir": own,
            "admin_socket": own / "admin.sock",
            "event_log": own / "events.jsonl",
        }

    def _agent(self, domain):
        return {
            "name": f"agent-{domain.partition('.')[0]}",
            "gateway": f"gw.{domain}",
            "address": host(domain),
            "tls": self._tls(f"agent.{domain}"),
            "executions": self.folder / domain / "executions.jsonl",
            "tasks": self.folder / domain / "tasks.jsonl",
        }

    def _client(self, domain):
        own = {"gateway": f"gw.{domain}", "address": lan(domain)}
        return own | {"tls": self._tls(f"noc-ops.{NOC}")}

    # What runs

    def start(self, domain, kind="gateway"):
        file = self.file(domain, kind)
        service = Gateway(file) if kind == "gateway" else LabAgent(load(file, AgentConfig))
        self.running[domain, kind] = service, asyncio.create_task(service.run())
        return service

    async def stop(self, domain, kind="gateway"):
        service, task = self.running.pop((domain, kind))
        service.stop()
        await task

    async def __aenter__(self):
        for domain in self.domains:
            if domain in OFFERS:
                self.start(domain, "agent")
            self.start(domain)
        await until(self.settled)
        return self

    async def __aexit__(self, *error):
        await asyncio.gather(*(self.stop(*name) for name in list(self.running)))

    def settled(self):
        """Every gateway has a route for everything that is offered."""
        names = {name for domain in self.domains for name in OFFERS.get(domain, ())}
        gateways = [
            service for (_, kind), (service, _) in self.running.items() if kind == "gateway"
        ]
        return all(names == {str(name) for name, _ in g.core.catalog()} for g in gateways)

    def gateway(self, domain):
        return self.running[domain, "gateway"][0]

    def path(self, domain, name=APPLY):
        """The best path, nearest first."""
        best = self.gateway(domain).core.best_exact(Capability.parse(name))
        return best and best.path[::-1]

    def client(self, who="noc-ops", domain=NOC):
        """HTTPS to the LAN side of a gateway."""
        tls = context(client_context, self.certificates, f"{who}.{domain}", "http/1.1")

        async def find(name):
            return Place(lan(domain), 8443, host(domain))

        there = ByAddress(find, tls)
        return httpx.AsyncClient(
            transport=there,
            base_url=f"https://gw.{domain}:8443",
            headers={"A2A-Version": "1.0"},
            timeout=20,
        )

    def admin(self, domain):
        """The admin API of a gateway, without the command line."""
        there = httpx.AsyncHTTPTransport(uds=str(self.folder / domain / "admin.sock"))
        return httpx.AsyncClient(transport=there, base_url="http://abr", trust_env=False)

    async def abr(self, domain, *argv):
        """The command an operator types: exit code, output and errors."""
        socket = str(self.folder / domain / "admin.sock")
        pipe = asyncio.subprocess.PIPE
        environment = os.environ | {"ABR_ADMIN_SOCKET": socket}
        done = await asyncio.create_subprocess_exec(
            ABR, *map(str, argv), stdout=pipe, stderr=pipe, env=environment
        )
        out, err = await done.communicate()
        return done.returncode, out.decode(), err.decode()

    def events(self, domain, *names):
        return [event for event in self._lines(domain, "events") if event["ev"] in names]

    def executions(self, domain):
        return self._lines(domain, "executions")

    def _lines(self, domain, name):
        return list(jsonl.read(self.folder / domain / f"{name}.jsonl"))


def write(file, tree):
    """YAML, with paths as text."""
    file.write_text(yaml.safe_dump(json.loads(json.dumps(tree, default=str))))


def _public(private):
    return base64.b64encode(keys.public_bytes(private)).decode()
