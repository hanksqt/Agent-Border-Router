"""The configuration files of a gateway, a lab agent and a client (Section 4.11)."""

from __future__ import annotations

import ssl
from collections.abc import Callable, Hashable, Iterable
from ipaddress import IPv4Address
from pathlib import Path
from typing import Annotated, Any, Literal, Self
from urllib.parse import urlsplit

import yaml
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    FilePath,
    PlainSerializer,
    PlainValidator,
    ValidationError,
    model_validator,
)

from abr import in_the_lab, pki
from abr.core.checks import Mode, Policy
from abr.names import Capability, check_domain
from abr.wire.messages import Role

SESSION_PORT = 61179
DATA_PORT = 8443


def load[T: Section](file: Path, kind: type[T]) -> T:
    """Raises OSError if it cannot be read, and ValueError with a line for each problem."""
    try:
        return kind.model_validate(yaml.safe_load(file.read_text()))
    except ValidationError as error:
        problems = _problems(error)
    except (yaml.YAMLError, UnicodeDecodeError) as error:
        problems = [str(error)]
    raise ValueError("\n  ".join([f"{file}:", *problems]))


def parse[T: Section](body: bytes, kind: type[T]) -> T:
    """The same for JSON from the admin API. Nothing at all is an empty object."""
    try:
        return kind.model_validate_json(body or b"{}")
    except ValidationError as error:
        raise ValueError("; ".join(_problems(error))) from None


def _problems(error: ValidationError) -> list[str]:
    return [
        ": ".join(filter(None, [".".join(map(str, found["loc"])), found["msg"]])).replace(
            "Value error, ", ""
        )
        for found in error.errors()
    ]


def _capability(value: object) -> Capability:
    return Capability.parse(str(value))


def _entry(text: str) -> str:
    """One entry of an import or export list (Section 3.15)."""
    if text.endswith("/"):
        check_domain(text[:-1])
    elif text != "*":
        Capability.parse(text)
    return text


def _agent_url(text: str) -> str:
    url = urlsplit(text)
    if url.scheme != "https" or url.username is not None or url.query or url.fragment:
        raise ValueError("expected a URL like https://10.20.0.10:9443/")
    IPv4Address(url.hostname or "")
    _ = url.port  # raises ValueError if it is none
    return text


type Port = Annotated[int, Field(ge=1, le=65535)]
type Name = Annotated[str, AfterValidator(check_domain)]  # of a domain or a host
type OfferName = Annotated[Capability, PlainValidator(_capability), PlainSerializer(str)]
type List = tuple[Annotated[str, AfterValidator(_entry)], ...]
type Attack = Literal["H0", "H1", "H1b", "H2", "H2b", "H2c", "H3", "H3b", "H4", "H7"]


class Section(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Tls(Section):
    certificate: FilePath
    key: FilePath
    ca: FilePath

    def server(self, alpn: str) -> ssl.SSLContext:
        return self._context(pki.server_context, alpn)

    def client(self, alpn: str) -> ssl.SSLContext:
        return self._context(pki.client_context, alpn)

    def _context(
        self, build: Callable[[Path, Path, Path, str], ssl.SSLContext], alpn: str
    ) -> ssl.SSLContext:
        try:
            return build(self.certificate, self.key, self.ca, alpn)
        except ssl.SSLError as error:  # it does not say which file
            raise ValueError(f"{self.certificate}, its key or its CA: {error}") from None


class Wan(Section):
    address: IPv4Address  # outgoing connections use it too
    session_port: Port = SESSION_PORT
    data_port: Port = DATA_PORT


class Lan(Section):
    address: IPv4Address
    port: Port = 8443


class Trust(Section):
    anchors: FilePath
    domains: FilePath


class Dns(Section):
    server: IPv4Address
    port: Port = 53
    # The SVCB parameter that says which protocol a record is for. DNS-AID calls it bap (3.23)
    protocol_key: int = Field(default=65402, ge=65280, le=65534)


class Neighbor(Section):
    domain: Name
    local_role: Literal["provider", "customer", "peer"]  # what we are to them
    imports: List = Field(default=(), alias="import")
    exports: List = Field(default=(), alias="export")
    prefer: int = Field(default=0, ge=0, le=99)
    max_routes: int = Field(default=1000, ge=1)
    address: IPv4Address | None = None  # instead of asking DNS

    @property
    def policy(self) -> Policy:
        return Policy(Role[self.local_role.upper()], self.imports, self.exports, self.prefer)


class Offer(Section):
    name: OfferName
    grant: FilePath
    safe: bool = False


class Agent(Section):
    name: str
    url: Annotated[str, AfterValidator(_agent_url)]
    server_name: Name  # in its certificate
    capabilities: tuple[Offer, ...]

    @property
    def place(self) -> tuple[str, int]:
        url = urlsplit(self.url)
        return url.hostname or "", url.port or 443


AT_START = {"attacker", "tls_key_log", "plain_lan"}  # these switches need a restart


class Lab(Section):
    """Switches for experiments (Section 4.16)."""

    mode: Mode = Mode.PATH
    leak_check: bool = True
    imports: dict[Name, List] = {}  # instead of the list of this neighbor
    longest_match_everywhere: bool = False
    attack: Attack | None = None
    next_hop_source: Literal["abrp", "static", "directory"] = "abrp"
    providers: tuple[Name, ...] = ()  # without ABRP the first one gets every request
    directory_ttl: float = Field(default=30, gt=0, allow_inf_nan=False)
    naive_retry: bool = False
    no_start_limit: bool = False
    extra: int = Field(default=0, ge=0, le=10_000)  # names below ours, if the grant allows them
    attacker: bool = False
    tls_key_log: Path | None = None
    plain_lan: bool = False  # HTTP on the LAN side, and whoever comes is a client

    @model_validator(mode="after")
    def _only_in_the_lab(self) -> Self:
        if not in_the_lab():
            raise ValueError("lab switches need ABR_LAB=1 in the environment")
        if self.attack and not self.attacker:
            why = "this gateway has no attack tool, its file does not say attacker: true"
            raise ValueError(why)
        if self.next_hop_source != "abrp" and not self.providers:
            raise ValueError(f"next_hop_source {self.next_hop_source} needs providers")
        return self

    def changed(self) -> dict[str, Any]:
        """The switches that make this gateway do something else than a normal one."""
        return self.model_dump(mode="json", exclude_defaults=True, exclude=AT_START)


class GatewayConfig(Section):
    domain: Name
    wan: Wan
    lan: Lan
    tls: Tls
    domain_key: FilePath
    trust: Trust
    dns: Dns | None = None
    hold_time: int = Field(default=3, ge=3, le=65535)
    route_lifetime: int = Field(default=60, ge=10, le=3600)
    neighbors: tuple[Neighbor, ...] = ()
    agents: tuple[Agent, ...] = ()
    request_start_limit: float = Field(default=10, gt=0, allow_inf_nan=False)
    state_dir: Path = Path("/var/lib/abr")
    admin_socket: Path = Path("/run/abr/admin.sock")
    event_log: Path | None = None
    lab: Lab | None = None

    @model_validator(mode="after")
    def _fits_together(self) -> Self:
        domains = [neighbor.domain for neighbor in self.neighbors]
        if self.domain in domains:
            raise ValueError(f"{self.domain} cannot be its own neighbor")
        lost = [neighbor.domain for neighbor in self.neighbors if not neighbor.address]
        if lost and not self.dns:
            raise ValueError(f"{lost[0]} has no address, and there is no dns.server to ask")
        only_once("two neighbors are", domains)
        hosts = [f"gw.{domain}" for domain in domains]
        only_once("two hosts are", [*hosts, *(agent.server_name for agent in self.agents)])
        offers = [offer.name for agent in self.agents for offer in agent.capabilities]
        only_once("two agents offer", offers)
        return self


class AgentConfig(Section):
    name: str
    gateway: Name  # in its certificate. Nobody else may ask
    address: IPv4Address
    port: Port = 9443
    tls: Tls
    executions: Path  # one line for every message it worked on
    tasks: Path  # one line for every change of a task, read again at the start


class ClientConfig(Section):
    gateway: Name  # in its certificate
    port: Port = 8443
    address: IPv4Address | None = None  # instead of what the system finds for its name
    tls: Tls


def only_once(what: str, things: Iterable[Hashable]) -> None:
    seen: set[Hashable] = set()
    for thing in things:
        if thing in seen:
            raise ValueError(f"{what} {thing}")
        seen.add(thing)
