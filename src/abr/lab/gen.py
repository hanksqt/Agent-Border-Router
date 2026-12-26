"""The lab as data, and everything both labs need, made from it (Sections 4.7 to 4.10)."""

from __future__ import annotations

import base64
import json
import shutil
import time
from collections.abc import Iterator
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter
from ipaddress import IPv4Address
from itertools import count
from pathlib import Path
from typing import Annotated, Any, Self

import yaml
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.x509 import load_pem_x509_certificate
from pydantic import Field, model_validator

from abr import ROOT, pki
from abr.config import List, Name, OfferName, Port, Section, load, only_once
from abr.crypto import grant, keys
from abr.names import Capability

FILE = ROOT / "lab/lab.yaml"
RUN = ROOT / "run"

HOUR = 3600
BACKDATED = 300  # seconds, for the same reason as in certificates
GRANTED = 24 * HOUR
CERTIFICATES_LEFT = 24 * HOUR  # what is left has to be enough for a long day in the lab
GRANTS_LEFT = HOUR
MAX_ROUTES = 2000  # for each neighbor. C1 announces 1,000 more than the usual limit allows

# Section 4.9. The two private parameters are those of DNS-AID
ZONE = """\
$ORIGIN {domain}.
$TTL {ttl}
@   IN SOA   ns.lab.example. hostmaster.lab.example. 1 3600 600 86400 60
@   IN NS    ns.lab.example.
gw  IN A     {at}
gw  IN SVCB  1 . alpn="abrp/1" port={session} ipv4hint={at} key65402="abrp"
gw  IN SVCB  2 . alpn="http/1.1" port={data} ipv4hint={at} key65402="a2a" key65409="agent-card.json"
"""
BLOCK = """\
{domain}:{port} {{
    bind {server}
    file {file}
    errors
}}
"""

type Label = Annotated[str, Field(pattern=r"^[a-z0-9-]+$")]  # it becomes the name of a folder


class Domain(Section):
    short: Label
    wan: IPv4Address
    lan: IPv4Address
    host: Label  # the node with its agent, or with its clients
    host_ip: IPv4Address
    loopback: int = Field(ge=1, le=254)  # the second octet of its addresses without Docker


class Provided(Section):
    provider: Name
    customer: Name

    @property
    def ends(self) -> list[tuple[str, str, str]]:
        """One domain, what it is to the other, and the other."""
        up, down = self.provider, self.customer
        return [(up, "provider", down), (down, "customer", up)]


class Lateral(Section):
    lateral: tuple[Name, Name]

    @property
    def ends(self) -> list[tuple[str, str, str]]:
        one, other = self.lateral
        return [(one, "peer", other), (other, "peer", one)]


class Offered(Section):
    name: OfferName
    safe: bool
    max_extra: int = Field(ge=0)
    offered_by: tuple[Name, ...]


class Claim(Section):
    name: OfferName
    by: Name


class Lists(Section):
    imports: List = Field(alias="import")
    exports: List = Field(alias="export")


class DnsServer(Section):
    address: IPv4Address
    port: Port
    loopback: IPv4Address
    loopback_port: Port
    ttl: int = Field(ge=0)


class Ports(Section):
    session: Port
    wan: Port
    lan: Port
    agent: Port


class LabData(Section):
    domains: dict[Name, Domain]
    relationships: tuple[Provided | Lateral, ...]
    namespaces: tuple[Name, ...]
    capabilities: tuple[Offered, ...]
    false_claims: tuple[Claim, ...]
    attackers: tuple[Name, ...]
    policy: dict[str, Lists]
    dns: DnsServer
    ports: Ports

    def roles(self, domain: str) -> dict[str, str]:
        """What a domain is to each of its neighbors (Section 4.5)."""
        ends = [end for link in self.relationships for end in link.ends]
        return {other: role for one, role, other in ends if one == domain}

    def offers(self, domain: str) -> dict[Capability, bool]:
        """What its agent does, and whether that is safe to repeat."""
        real = {o.name: o.safe for o in self.capabilities if domain in o.offered_by}
        return real | {claim.name: False for claim in self.false_claims if claim.by == domain}

    @model_validator(mode="after")
    def _fits_together(self) -> Self:
        pairs = [sorted((one, other)) for link in self.relationships for one, _, other in link.ends]
        for key, names in {
            "relationships": [name for pair in pairs for name in pair],
            "capabilities": [name for offered in self.capabilities for name in offered.offered_by],
            "false_claims": [claim.by for claim in self.false_claims],
            "attackers": self.attackers,
            "policy": self.policy.keys() - {"default"},
        }.items():
            for name in names:
                if name not in self.domains:
                    raise ValueError(f"{key} name {name}, which is no domain here")
        if "default" not in self.policy:
            raise ValueError("policy has no default")
        for offered in self.capabilities:
            namespace = offered.name.namespace
            if namespace not in self.namespaces:
                why = f"nobody has a key for {namespace}, the namespace of {offered.name}"
                raise ValueError(why)
        only_once("two capabilities are", [offered.name for offered in self.capabilities])
        domains = self.domains.values()
        only_once("two short names are", [domain.short for domain in domains])
        only_once("two hosts are", [domain.host for domain in domains])
        only_once("two loopback numbers are", [domain.loopback for domain in domains])
        only_once("two addresses are", [ip for d in domains for ip in (d.wan, d.lan, d.host_ip)])
        for one, other in pairs:
            if one == other:
                raise ValueError(f"{one} cannot be its own neighbor")
        # Every link has two ends, so every pair is in the list twice
        only_once("two relationships are between", [" and ".join(pair) for pair in pairs[::2]])
        self._no_circle()
        return self

    def _no_circle(self) -> None:
        """Nobody can be the provider of its own provider, or routes may never settle (2.4)."""
        providers: dict[str, set[str]] = {domain: set() for domain in self.domains}
        for link in self.relationships:
            if isinstance(link, Provided):
                providers[link.customer].add(link.provider)
        try:
            TopologicalSorter(providers).prepare()
        except CycleError as error:
            raise ValueError(f"providers in a circle: {', '.join(error.args[1])}") from None


ETC = Path("/etc/abr")  # the folder of a node, as its container sees it


@dataclass(frozen=True, slots=True)
class Site:
    """One domain in one of the two labs: its addresses, and where its processes find files."""

    wan: str
    lan: str
    host: str
    dns: tuple[IPv4Address, int]
    gateway: Path  # certificate, keys and grants of the gateway
    client: Path  # certificates of the agent or the clients
    lib: Path  # what has to survive a crash
    log: Path
    run: Path  # the admin socket
    keys: Path | None = None  # of all TLS connections, so that a capture can be decrypted


def generate(file: Path, run: Path) -> LabData:
    """Makes run/lab and run/local, with new keys. Whatever was there before is gone.

    Raises OSError or ValueError. If `file` is wrong, nothing was touched.
    """
    lab, run = load(file, LabData), run.resolve()
    nodes, local = run / "lab/nodes", run / "local"
    for old in (run / "lab", local):
        if old.exists():
            shutil.rmtree(old)

    ca = pki.create_ca(run / "lab/ca")
    owners = {name: keys.new_key() for name in lab.namespaces}
    own = {domain: keys.new_key() for domain in lab.domains}
    (run / "lab/ns").mkdir()
    serials = count(1)
    for namespace, private in owners.items():
        keys.save_private(run / f"lab/ns/{namespace}.key", private)

    for domain, data in lab.domains.items():
        gateway, host, there = nodes / f"gw-{data.short}", nodes / data.host, local / data.short
        there.mkdir(parents=True)
        pki.issue_leaf(ca, f"gw.{domain}", gateway / "tls")
        keys.save_private(gateway / "domain.key", own[domain])
        _yaml(gateway / "domains.yaml", _trusted(own))
        _yaml(gateway / "anchors.yaml", _trusted(owners))
        _grants(lab, domain, gateway, owners, own[domain], serials)
        if lab.offers(domain):
            clients = {}
            pki.issue_leaf(ca, f"agent.{domain}", host / "tls")
        else:  # the second client shows that nobody sees the tasks of another one
            clients = {"client": data.host, "guest": f"{data.short}-guest"}
            for client in clients.values():
                pki.issue_leaf(ca, f"{client}.{domain}", host / client)

        container, process = _sites(lab, data, gateway, host, there)
        for site, at_gateway, at_host in ((container, gateway, host), (process, there, there)):
            _yaml(at_gateway / "gateway.yaml", _gateway(lab, domain, site))
            if not clients:
                _yaml(at_host / "agent.yaml", _agent(lab, domain, site))
                _yaml(at_gateway / "straight.yaml", _straight(lab, domain, site))
            for kind, client in clients.items():
                _yaml(at_host / f"{kind}.yaml", _client(lab, domain, site, client))

    # Containerlab needs these folders even if nothing is in them
    (nodes / "inet").mkdir()
    (run.parent / ".secrets").mkdir(mode=0o700, exist_ok=True)
    _dns(lab, nodes / "dns", ETC, (lab.dns.address, lab.dns.port), local=False)
    _dns(lab, local / "dns", local / "dns", (lab.dns.loopback, lab.dns.loopback_port), local=True)
    # The last file. If it is there, all others are too
    (run / "lab/lab.yaml").write_bytes(file.read_bytes())
    return lab


def check(file: Path, run: Path, now: float | None = None) -> LabData:
    """The lab that was made from this file. Raises ValueError if it cannot be used any more."""
    now = time.time() if now is None else now
    made, nodes = run / "lab/lab.yaml", run / "lab/nodes"
    if not (made.exists() and (run / "local").exists()):  # make clean removes the second one
        raise ValueError(f"there is no lab in {run}, run make lab-gen")
    if made.read_bytes() != file.read_bytes():
        raise ValueError(f"{file} has changed since the lab was made, run make lab-gen")
    certificates = [
        load_pem_x509_certificate(pem.read_bytes()).not_valid_after_utc.timestamp()
        for pem in nodes.glob("*/*/c*.pem")
    ]
    if min(certificates) - now < CERTIFICATES_LEFT:
        raise ValueError("the certificates of the lab end in less than a day, run make lab-gen")
    grants = [grant.parse(blob.read_bytes()).not_after for blob in nodes.glob("*/grants/*")]
    if min(grants) - now < GRANTS_LEFT:
        raise ValueError("the grants of the lab end in less than an hour, run make lab-gen")
    return load(made, LabData)


def loopback(domain: Domain) -> tuple[str, str, str]:
    """WAN, LAN and host of a domain without Docker (Section 4.10)."""
    n = domain.loopback
    return f"127.{n}.0.2", f"127.{n}.1.1", f"127.{n}.1.10"


# The files


def _sites(lab: LabData, data: Domain, gateway: Path, host: Path, local: Path) -> tuple[Site, Site]:
    """The same domain as containers and as processes."""
    lib, log, run = Path("/var/lib/abr"), Path("/var/log/abr"), Path("/run/abr")
    addresses = str(data.wan), str(data.lan), str(data.host_ip)
    dns, loopback_dns = (lab.dns.address, lab.dns.port), (lab.dns.loopback, lab.dns.loopback_port)
    return (
        Site(*addresses, dns, ETC, ETC, lib, log, run, log / "keys.log"),
        Site(*loopback(data), loopback_dns, gateway, host, local, local, local),
    )


def _grants(
    lab: LabData,
    domain: str,
    gateway: Path,
    owners: dict[str, Ed25519PrivateKey],
    own: Ed25519PrivateKey,
    serials: Iterator[int],
) -> None:
    """What the owners of the namespaces allow this domain, and what it claims itself."""
    (gateway / "grants").mkdir()
    now = int(time.time())
    signed = [
        (offered.name, offered.max_extra, owners[offered.name.namespace])
        for offered in lab.capabilities
        if domain in offered.offered_by
    ]
    signed += [(claim.name, 0, own) for claim in lab.false_claims if claim.by == domain]
    for name, max_extra, signer in signed:
        what = grant.Grant(
            serial=next(serials),
            not_before=now - BACKDATED,
            not_after=now + GRANTED,
            namespace=name.namespace,
            prefix=name.name,
            max_extra=max_extra,
            origin=domain,
        )
        (gateway / _grant(name)).write_bytes(grant.issue(signer, what))


def _gateway(lab: LabData, domain: str, site: Site) -> dict[str, Any]:
    lists = lab.policy.get(domain, lab.policy["default"])
    offers = [
        {"name": str(name), "grant": site.gateway / _grant(name), "safe": safe}
        for name, safe in lab.offers(domain).items()
    ]
    agent = {
        "name": lab.domains[domain].host,
        "url": f"https://{site.host}:{lab.ports.agent}/",
        "server_name": f"agent.{domain}",
        "capabilities": offers,
    }
    return {
        "domain": domain,
        "wan": {
            "address": site.wan,
            "session_port": lab.ports.session,
            "data_port": lab.ports.wan,
        },
        "lan": {"address": site.lan, "port": lab.ports.lan},
        "tls": _tls(site.gateway / "tls"),
        "domain_key": site.gateway / "domain.key",
        "trust": {
            "anchors": site.gateway / "anchors.yaml",
            "domains": site.gateway / "domains.yaml",
        },
        "dns": {"server": str(site.dns[0]), "port": site.dns[1]},
        "neighbors": [
            {
                "domain": other,
                "local_role": role,
                "import": lists.imports,
                "export": lists.exports,
                "max_routes": MAX_ROUTES,
            }
            for other, role in lab.roles(domain).items()
        ],
        "agents": [agent] if offers else [],
        "state_dir": site.lib,
        "admin_socket": site.run / "admin.sock",
        "event_log": site.log / "events.jsonl",
        "lab": {"attacker": domain in lab.attackers, "tls_key_log": site.keys},
    }


def _agent(lab: LabData, domain: str, site: Site) -> dict[str, Any]:
    return {
        "name": lab.domains[domain].host,
        "gateway": f"gw.{domain}",
        "address": site.host,
        "port": lab.ports.agent,
        "tls": _tls(site.client / "tls"),
        "executions": site.log / "executions.jsonl",
        "tasks": site.lib / "tasks.jsonl",
    }


def _client(lab: LabData, domain: str, site: Site, name: str) -> dict[str, Any]:
    return {
        "gateway": f"gw.{domain}",
        "address": site.lan,
        "port": lab.ports.lan,
        "tls": _tls(site.client / name),
    }


def _straight(lab: LabData, domain: str, site: Site) -> dict[str, Any]:
    """From a gateway to its own agent. Nobody else may talk to that (C2)."""
    return {
        "gateway": f"agent.{domain}",
        "address": site.host,
        "port": lab.ports.agent,
        "tls": _tls(site.gateway / "tls"),
    }


def _tls(folder: Path) -> dict[str, Path]:
    return {
        "certificate": folder / "cert.pem",
        "key": folder / "key.pem",
        "ca": folder / "ca.pem",
    }


def _grant(name: Capability) -> str:
    return f"grants/{name.namespace}_{name.name}.grant"


def _dns(
    lab: LabData, folder: Path, seen: Path, server: tuple[IPv4Address, int], *, local: bool
) -> None:
    """A Corefile and one zone per domain. `seen` is this folder as CoreDNS sees it."""
    folder.mkdir()
    blocks = ""
    for domain, data in lab.domains.items():
        file = f"{domain}.zone"
        at, ports = loopback(data)[0] if local else data.wan, lab.ports
        blocks += BLOCK.format(domain=domain, server=server[0], port=server[1], file=seen / file)
        (folder / file).write_text(
            ZONE.format(
                domain=domain, ttl=lab.dns.ttl, at=at, session=ports.session, data=ports.wan
            )
        )
    (folder / "Corefile").write_text(blocks)


def _yaml(file: Path, tree: dict[str, Any]) -> None:
    plain = json.loads(json.dumps(tree, default=str))  # paths become text, and tuples lists
    file.write_text(yaml.safe_dump(plain, sort_keys=False))


def _trusted(private: dict[str, Ed25519PrivateKey]) -> dict[str, list[str]]:
    """A trust file: the public key of each of these names."""
    return {
        name: [base64.b64encode(keys.public_bytes(key)).decode()] for name, key in private.items()
    }
