"""The routing core: what the neighbors told us, what we choose, and what we tell them."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Protocol

from abr.core.checks import Context, CoreConfig, judge
from abr.core.reasons import Reason
from abr.crypto.keys import KeyStore
from abr.names import Capability
from abr.wire.codec import UnusableRoute
from abr.wire.messages import SAFE, Origin, Role, Route, Update

# By what we are to the neighbor. Our own agents come before all of them
PREFERENCE = {Role.PROVIDER: 300, Role.PEER: 200, Role.CUSTOMER: 100}


class Clock(Protocol):
    """Python's time module is one."""

    def time(self) -> float: ...
    def monotonic(self) -> float: ...


class Events(Protocol):
    def write(self, ev: str, **fields: object) -> None: ...


@dataclass(frozen=True, slots=True)
class Heard:
    route: Route
    refused: tuple[Reason, str] | None  # as judge() says


@dataclass(frozen=True, slots=True)
class Best:
    via: str  # the neighbor that sent the route, or our own domain
    route: Route

    @property
    def path(self) -> list[str]:
        return [hop.domain for hop in self.route.path]


class RoutingCore:
    def __init__(self, config: CoreConfig, keys: KeyStore, clock: Clock, events: Events) -> None:
        self.on_change: Callable[[str], None] = lambda domain: None
        self._config = config
        self._keys = keys
        self._clock = clock
        self._events = events
        self._local: dict[Capability, Route] = {}  # our own agents, the path is still empty
        self._heard: dict[str, dict[Capability, Heard]] = {}  # for every neighbor with a session
        self._best: dict[Capability, Best] = {}

    # From the session manager

    def neighbor_up(self, domain: str) -> None:
        self._heard[domain] = {}

    def neighbor_down(self, domain: str) -> None:
        self._decide(self._heard.pop(domain))

    def received(self, domain: str, update: Update) -> None:
        heard = self._heard[domain]
        for name in update.withdrawn:
            heard.pop(name, None)
        if route := update.route:
            # It replaces the old one even if it is refused, or a neighbor could keep that alive
            heard[route.capability] = self._judged(domain, route)
        self._decide([*update.withdrawn, *([route.capability] if route else [])])

    def unusable(self, domain: str, error: UnusableRoute) -> None:
        """It counts as a withdrawal (Section 3.18)."""
        ev = "bad_name" if error.bad_name else "treat_as_withdraw"
        self._events.write(ev, neighbor=domain, capability=error.capability, why=error.why)
        announced = (error.capability,) if error.capability else ()
        self.received(domain, Update(withdrawn=(*error.withdrawn, *announced)))

    # From the agent monitor

    def local_up(self, name: Capability, grant: bytes, safe: bool, card_digest: bytes) -> None:
        issued = int(self._clock.time() * 1000)
        origin = Origin(issued, self._config.lifetime, SAFE if safe else 0, card_digest)
        self._local[name] = Route(name, origin, (), grant)
        self._decide([name])

    def local_down(self, name: Capability) -> None:
        self._local.pop(name, None)
        self._decide([name])

    # For the forwarder

    def best_for(self, name: Capability) -> Best | None:
        """The longest announced name that covers this one, for the first gateway."""
        return next(filter(None, map(self._best.get, name.shorter_names())), None)

    def best_exact(self, name: Capability) -> Best | None:
        """For every later gateway."""
        return self._best.get(name)

    def best_to(self, name: Capability, origin: str) -> Best | None:
        """The best route that starts at this domain, for follow-ups to a task."""
        return self._choose(name, origin)

    # The decision

    def _judged(self, domain: str, route: Route) -> Heard:
        context = Context(self._config, self._keys, self._clock.time())
        heard = Heard(route, judge(route, domain, context))
        if heard.refused:
            reason, who = heard.refused
            self._events.write(
                "route_refused",
                neighbor=domain,
                capability=route.capability,
                reason=reason,
                path=[hop.domain for hop in route.path],
                **({"who": who} if who else {}),
            )
        return heard

    def _choose(self, name: Capability, origin: str | None = None) -> Best | None:
        """Section 3.14."""
        me = self._config.domain
        if name in self._local and origin in (None, me):
            return Best(me, self._local[name])
        usable = [
            Best(domain, heard.route)
            for domain, routes in self._heard.items()
            if (heard := routes.get(name))
            and not heard.refused
            and origin in (None, heard.route.path[0].domain)
        ]
        return min(usable, key=self._rank, default=None)

    def _rank(self, best: Best) -> tuple[int, int, str]:
        policy = self._config.neighbors[best.via]
        return -PREFERENCE[policy.role] - policy.prefer, len(best.route.path), best.via

    def _decide(self, names: Iterable[Capability]) -> None:
        """Choose again for each of these names."""
        for name in dict.fromkeys(names):
            old, new = self._best.pop(name, None), self._choose(name)
            if new:
                self._best[name] = new
            before, after = old and (old.via, old.path), new and (new.via, new.path)
            if before != after:  # a refresh is no change
                via, path = after or (None, [])
                self._events.write("best_changed", capability=name, via=via, path=path)
