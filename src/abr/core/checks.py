"""The 20 checks on a received route, in the order of Section 3.13."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from abr.core.reasons import Reason
from abr.crypto import grant, path
from abr.crypto.keys import KeyStore
from abr.names import Capability
from abr.wire.messages import Direction, Role, Route

CLOCK_DIFFERENCE = 5.0  # seconds the clock of an origin may be ahead of ours

# How a route has to arrive, by what we are to the neighbor
ARRIVES = {
    Role.PROVIDER: Direction.UP,
    Role.PEER: Direction.LATERAL,
    Role.CUSTOMER: Direction.DOWN,
}


class Mode(StrEnum):
    """How much is checked. Only `path` is safe, the other two are for experiments."""

    OFF = "off"  # skips checks 7 to 18
    ORIGIN = "origin"  # skips checks 16 to 18
    PATH = "path"


@dataclass(frozen=True, slots=True)
class Policy:
    """What we agreed on with one neighbor."""

    role: Role  # what we are to them
    imports: tuple[str, ...] = ()  # nothing listed means nothing allowed (RFC 8212)
    exports: tuple[str, ...] = ()
    prefer: int = 0  # more wins, but only among neighbors with the same role

    def __post_init__(self) -> None:
        if not 0 <= self.prefer <= 99:
            raise ValueError(f"prefer is 0 to 99, not {self.prefer}")


@dataclass(frozen=True, slots=True)
class CoreConfig:
    domain: str
    private: Ed25519PrivateKey  # signs our own hop
    neighbors: Mapping[str, Policy]
    lifetime: int = 60  # of our own routes, in seconds
    mode: Mode = Mode.PATH
    leak_check: bool = True


@dataclass(frozen=True, slots=True)
class Context:
    """Everything a check may look at, besides the route and who sent it."""

    config: CoreConfig
    keys: KeyStore
    now: float  # seconds since 1970


def expires(route: Route) -> float:
    """When its lifetime runs out, in seconds since 1970."""
    return route.origin.issued / 1000 + route.origin.lifetime


def allows(entries: Iterable[str], capability: Capability) -> bool:
    """Is it on an import or export list? An entry is *, a namespace/, or a name (Section 3.15)."""
    name = str(capability)
    return any(
        entry in ("*", name) or name.startswith(entry if entry.endswith("/") else f"{entry}.")
        for entry in entries
    )


def outcomes(refused: Reason | None, config: CoreConfig) -> dict[Reason, str]:
    """What became of each check on a route that ended like this, for the operator."""
    codes = list(Reason)
    off = {
        *(codes[6:15] if config.mode is Mode.OFF else ()),
        *(codes[15:18] if config.mode is not Mode.PATH else ()),
        *(codes[18:] if not config.leak_check else ()),
    }
    last = codes.index(refused) if refused else len(codes)
    ends = ["passed"] * last + ["failed"] + ["not reached"] * len(codes)
    return {code: "off" if code in off else end for code, end in zip(codes, ends, strict=False)}


def judge(route: Route, neighbor: str, context: Context) -> tuple[Reason, str] | None:
    """Why the route is refused, and for codes 16 to 18 the domain at fault. None: it is good."""
    config, now = context.config, context.now
    policy = config.neighbors[neighbor]
    domains = [hop.domain for hop in route.path]
    if domains[-1] != neighbor:
        return Reason.FIRST_HOP_MISMATCH, ""
    if config.domain in domains:
        return Reason.LOOP, ""
    if len(set(domains)) < len(domains):
        return Reason.DUPLICATE_DOMAIN, ""
    if route.origin.issued / 1000 > now + CLOCK_DIFFERENCE:
        return Reason.FROM_FUTURE, ""
    if expires(route) < now:
        return Reason.EXPIRED, ""
    if not allows(policy.imports, route.capability):
        return Reason.POLICY_DENIED, ""
    if config.mode is not Mode.OFF:
        reason = grant.check(route.grant, route.capability, domains[0], context.keys, now)
        if reason:
            return reason, ""
    if config.mode is Mode.PATH:
        fault = path.check(route, config.domain, context.keys)
        if fault:
            return fault
    if config.leak_check:
        if route.path[-1].direction != ARRIVES[policy.role]:
            return Reason.DIRECTION_MISMATCH, ""
        if not path.is_valley_free(route.path):
            return Reason.ROUTE_LEAK, ""
    return None
