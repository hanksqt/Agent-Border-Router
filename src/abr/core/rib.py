"""The routing core: what the neighbors told us, what we choose, and what we tell them."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from typing import Protocol

from abr.core.checks import Context, CoreConfig, allows, expires, judge
from abr.core.reasons import Reason
from abr.crypto.keys import KeyStore
from abr.crypto.path import extend
from abr.names import Capability
from abr.wire.codec import UnusableRoute
from abr.wire.messages import MAX_HOPS, SAFE, Direction, Origin, Role, Route, Update

PREFERENCE = {Role.PROVIDER: 300, Role.PEER: 200, Role.CUSTOMER: 100}  # by what we are to them
OWN = 1000  # preference of our own agents
LEAVES = {
    Role.PROVIDER: Direction.DOWN,
    Role.PEER: Direction.LATERAL,
    Role.CUSTOMER: Direction.UP,
}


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

    @property
    def origin(self) -> str:
        return self.route.path[0].domain if self.route.path else self.via

    @property
    def safe(self) -> bool:
        """A request can be repeated without harm. The origin signs this."""
        return self.route.origin.safe


@dataclass(frozen=True, slots=True)
class Candidate:
    """A stored route as the operator sees it."""

    via: str
    route: Route
    preference: int
    best: bool = True
    blocked: bool = False
    refused: tuple[Reason, str] | None = None


class _Session:
    """Two of the three tables for one neighbor. They live as long as the session."""

    def __init__(self, names: Iterable[Capability]) -> None:
        self.heard: dict[Capability, Heard] = {}
        self.told: dict[Capability, Route] = {}  # without our own hop
        self.todo = dict.fromkeys(names)  # names that need another look, in order
        self.first_table = True  # until End-of-RIB is sent


class RoutingCore:
    def __init__(self, config: CoreConfig, keys: KeyStore, clock: Clock, events: Events) -> None:
        self.on_change: Callable[[str], None] = lambda domain: None
        self.config = config
        self._keys = keys
        self._clock = clock
        self._events = events
        self._local: dict[Capability, Route] = {}  # our own agents, the path is still empty
        self._sessions: dict[str, _Session] = {}
        self._best: dict[Capability, Best] = {}  # the third table
        self._blocked: dict[str, float] = {}  # until when, on the monotonic clock

    # From the session manager

    def neighbor_up(self, domain: str) -> None:
        self._sessions[domain] = _Session(sorted(self._best, key=str))
        self.on_change(domain)

    def neighbor_down(self, domain: str) -> None:
        self._decide(self._sessions.pop(domain).heard)

    def received(self, domain: str, update: Update) -> None:
        heard = self._sessions[domain].heard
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

    def next_update(self, domain: str) -> Update | None:
        """What this neighbor should hear now (Section 3.17). Call it until it returns None."""
        session = self._sessions.get(domain)
        if not session:
            return None
        while session.todo:
            name = next(iter(session.todo))
            del session.todo[name]
            route = self._export(domain, name)
            if route == session.told.get(name):
                continue
            if not route:
                del session.told[name]
                return Update(withdrawn=(name,))
            session.told[name] = route
            config = self.config
            direction = LEAVES[config.neighbors[domain].role]
            return Update(route=extend(config.private, route, config.domain, direction, domain))
        if session.first_table:
            session.first_table = False
            return Update()  # End-of-RIB
        return None

    def _export(self, domain: str, name: Capability) -> Route | None:
        """The route this neighbor may know now (Section 3.15), without our own hop."""
        best = self._best.get(name)
        if not best or domain in best.path or len(best.path) == MAX_HOPS:
            return None
        return best.route if self.open_to(domain, name, best.via) else None

    def open_to(self, domain: str, name: Capability, via: str) -> bool:
        """Whether this neighbor may know our way through `via`, and so whether it may use it."""
        neighbors = self.config.neighbors
        if not allows(neighbors[domain].exports, name):
            return False
        if via == self.config.domain:
            return True
        # What a peer or a provider told us is only for customers
        return Role.PROVIDER in (neighbors[via].role, neighbors[domain].role)

    # From the agent monitor

    def local_up(self, name: Capability, grant: bytes, safe: bool, card_digest: bytes) -> None:
        issued = int(self._clock.time() * 1000)
        origin = Origin(issued, self.config.lifetime, SAFE if safe else 0, card_digest)
        self._local[name] = Route(name, origin, (), grant)
        self._decide([name])

    def local_down(self, name: Capability) -> None:
        self._local.pop(name, None)
        self._decide([name])

    # Time, and what the operator changes

    def tick(self) -> None:
        """Once per second: refresh our own routes, drop expired ones, end blocks (3.16)."""
        now = self._clock.time()
        changed: list[Capability] = []
        for name, route in self._local.items():
            age = now - route.origin.issued / 1000
            if not 0 <= age < route.origin.lifetime / 3:  # below 0 after our clock jumped back
                origin = replace(route.origin, issued=int(now * 1000))
                self._local[name] = replace(route, origin=origin)
                changed.append(name)
        for domain, session in self._sessions.items():
            expired = [name for name, heard in session.heard.items() if expires(heard.route) < now]
            for name in expired:
                del session.heard[name]
                self._events.write("route_expired", neighbor=domain, capability=name)
                changed.append(name)
        for domain, end in list(self._blocked.items()):
            if end <= self._clock.monotonic():
                del self._blocked[domain]
                changed += self._heard_from(domain)
        self._decide(changed)

    def block(self, domain: str, seconds: float) -> None:
        """Requests to it fail, so its routes are out of the choice for a while."""
        self._blocked[domain] = self._clock.monotonic() + seconds
        self._decide(self._heard_from(domain))

    def _heard_from(self, domain: str) -> list[Capability]:
        return list(self._sessions[domain].heard) if domain in self._sessions else []

    def reconfigure(self, config: CoreConfig, keys: KeyStore) -> None:
        """New lists, keys or mode for the same neighbors: judge every stored route again."""
        self.config, self._keys = config, keys
        for domain, session in self._sessions.items():
            for name, heard in session.heard.items():
                session.heard[name] = self._judged(domain, heard.route)
        self._decide([name for session in self._sessions.values() for name in session.heard])
        self._look_again(sorted(self._best, key=str))  # the export lists may be new too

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

    def catalog(self) -> list[tuple[Capability, bool]]:
        """Every name with a valid route now, and whether it is safe."""
        return [(name, self._best[name].safe) for name in sorted(self._best, key=str)]

    def candidates(self) -> list[Candidate]:
        """Every stored route by name, the best one first and the refused ones last."""
        found = [Candidate(self.config.domain, route, OWN) for route in self._local.values()]
        for domain, session in self._sessions.items():
            for name, heard in session.heard.items():
                best = name in self._best and self._best[name].via == domain
                blocked = domain in self._blocked
                weight = self._preference(domain)
                found.append(Candidate(domain, heard.route, weight, best, blocked, heard.refused))

        def order(one: Candidate) -> tuple[str, bool, bool, int, int, str]:
            rank = -one.preference, len(one.route.path), one.via
            return str(one.route.capability), not one.best, one.refused is not None, *rank

        return sorted(found, key=order)

    # The decision

    def _judged(self, domain: str, route: Route) -> Heard:
        context = Context(self.config, self._keys, self._clock.time())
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
        me = self.config.domain
        if name in self._local and origin in (None, me):
            return Best(me, self._local[name])
        usable = [
            Best(domain, heard.route)
            for domain, session in self._sessions.items()
            if (heard := session.heard.get(name))
            and not heard.refused
            and domain not in self._blocked
            and origin in (None, heard.route.path[0].domain)
        ]
        return min(usable, key=self._rank, default=None)

    def _rank(self, best: Best) -> tuple[int, int, str]:
        return -self._preference(best.via), len(best.route.path), best.via

    def _preference(self, domain: str) -> int:
        policy = self.config.neighbors[domain]
        return PREFERENCE[policy.role] + policy.prefer

    def _decide(self, names: Iterable[Capability]) -> None:
        """Choose again for each of these names, and let the neighbors know that we did."""
        changed = []
        for name in dict.fromkeys(names):
            old, new = self._best.pop(name, None), self._choose(name)
            if new:
                self._best[name] = new
            if new != old:
                changed.append(name)
            before, after = old and (old.via, old.path), new and (new.via, new.path)
            if before != after:  # a refresh is no change
                via, path = after or (None, [])
                self._events.write("best_changed", capability=name, via=via, path=path)
        if changed:
            self._look_again(changed)

    def _look_again(self, names: Iterable[Capability]) -> None:
        """There may be news about these names for every neighbor."""
        for domain in sorted(self._sessions):
            self._sessions[domain].todo.update(dict.fromkeys(names))
            self.on_change(domain)
