"""The session state machine of Section 3.11, one per neighbor.

It opens no sockets and does not look at a clock of its own. Every event goes in as a method call
and comes back as a list of actions, which the caller carries out in that order.
"""

from __future__ import annotations

import random
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum

from abr.names import Capability
from abr.wire.codec import UnusableRoute, WireError
from abr.wire.messages import Keepalive, Message, Notification, Open, Role, Update

LOWEST_HOLD_TIME = 3
OPEN_TIME = 5.0
FIRST_WAIT = 0.2  # before the next dial, doubled each time
LONGEST_WAIT = 5.0
STABLE_TIME = 10.0  # a session that lasted this long starts the waits again
PENALTY = 60.0  # after too many routes

FITTING_ROLES = {
    (Role.PROVIDER, Role.CUSTOMER),
    (Role.CUSTOMER, Role.PROVIDER),
    (Role.PEER, Role.PEER),
}


class State(Enum):
    IDLE = "idle"
    CONNECT = "connect"
    OPEN_SENT = "open_sent"
    OPEN_CONFIRM = "open_confirm"
    ESTABLISHED = "established"


@dataclass(frozen=True, slots=True)
class SessionConfig:
    domain: str  # our own
    neighbor: str
    role: Role  # what we are to the neighbor
    boot_id: bytes
    software: str = ""
    hold_time: int = LOWEST_HOLD_TIME
    max_routes: int = 1000

    @property
    def dials(self) -> bool:
        """The domain whose name sorts first dials, so two connections can never cross."""
        return self.domain < self.neighbor


@dataclass(frozen=True, slots=True)
class Dial:
    """Connect to the neighbor, then call connected() or closed()."""


@dataclass(frozen=True, slots=True)
class Send:
    message: Message


@dataclass(frozen=True, slots=True)
class Close:
    why: str


@dataclass(frozen=True, slots=True)
class Reset:
    """Like Close, but without waiting for data that will never be acknowledged."""

    why: str


@dataclass(frozen=True, slots=True)
class SessionUp:
    hold: int
    seconds: float  # since the connection


@dataclass(frozen=True, slots=True)
class SessionDown:
    why: str


@dataclass(frozen=True, slots=True)
class Deliver:
    update: Update | UnusableRoute


type Action = Dial | Send | Close | Reset | SessionUp | SessionDown | Deliver


class SessionFsm:
    def __init__(
        self,
        config: SessionConfig,
        clock: Callable[[], float],
        jitter: Callable[[], float] = random.random,
    ) -> None:
        self.config = config
        self.state = State.IDLE
        self.since = clock()  # when it entered this state
        self.hold_time = config.hold_time
        self._clock = clock
        self._jitter = jitter
        self._wait = FIRST_WAIT
        self._down_until = 0.0
        self._shut = False
        self._connected_at = 0.0
        self._routes: set[Capability] = set()  # what the neighbor announces at the moment
        self._timers: dict[str, float] = {}
        self.open()

    def deadline(self) -> float | None:
        """When tick() has something to do."""
        return min(self._timers.values(), default=None)

    def accepts(self) -> bool:
        """May this neighbor connect to us now? The other checks of Section 3.3 come first."""
        return not (self.config.dials or self._shut or self._clock() < self._down_until)

    # Events

    def tick(self) -> list[Action]:
        """A timer may have run out. Does one thing at a time."""
        now = self._clock()
        due = {name for name, at in self._timers.items() if at <= now}
        if "dial" in due:  # T1
            self._enter(State.CONNECT)
            return [Dial()]
        if "open" in due:  # T9
            return self._refuse(4, 0, "open timer expired")
        if "hold" in due:  # T17
            return self._end(Reset("hold timer expired"), Notification(4, 0, "hold timer expired"))
        if "stuck" in due:  # T18
            return self._end(Reset("the neighbor does not read, send hold timer expired"))
        if "keepalive" in due:  # T14
            self._sent_something()
            return [Send(Keepalive())]
        return []

    def connected(self) -> list[Action]:
        """A connection is up and passed the checks of Section 3.3."""
        if self.state is not State.CONNECT and not self.accepts():  # T3
            return [Close("this neighbor may not connect now")]
        config = self.config
        self._connected_at = self._clock()
        self._enter(State.OPEN_SENT, open=OPEN_TIME)  # T2, T4
        return [
            Send(
                Open(config.hold_time, config.role, config.boot_id, config.domain, config.software)
            )
        ]

    def received(self, message: Message | WireError | UnusableRoute) -> list[Action]:
        """The next message, or what the codec raised instead."""
        match self.state, message:
            case ((State.IDLE | State.CONNECT), _):
                return []
            case _, Notification(code, subcode, text):  # T19
                return self._end(Close(f"notification {code}/{subcode} received: {text}"))
            case _, WireError():  # T7 for 2/1, T20
                return self._refuse(message.code, message.subcode, message.text)
            case State.OPEN_SENT, Open():
                return self._opened(message)
            case State.OPEN_SENT, _:  # T8
                return self._refuse(5, 1, "expected OPEN")
            case State.OPEN_CONFIRM, Keepalive():  # T10
                self._routes.clear()
                self._enter(State.ESTABLISHED, hold=self.hold_time, keepalive=self._third())
                return [SessionUp(self.hold_time, self._clock() - self._connected_at)]
            case State.OPEN_CONFIRM, _:  # T11
                return self._refuse(5, 2, "expected KEEPALIVE")
            case State.ESTABLISHED, Open():  # T15
                return self._refuse(5, 3, "OPEN in an established session")
            case State.ESTABLISHED, (Update() | UnusableRoute()):
                return self._updated(message)
        self._timers["hold"] = self._clock() + self.hold_time  # T13
        return []

    def closed(self, why: str) -> list[Action]:
        """The connection is gone, or there never was one."""
        return [] if self.state is State.IDLE else self._end(Close(why))  # T5, T21

    def replaced(self) -> list[Action]:
        """The same neighbor has a new connection. Call connected() for it afterwards."""
        return self._cease(7, "replaced by a newer connection")  # T23

    def shut(self) -> list[Action]:
        """T22. The neighbor stays down until open()."""
        self._shut = True
        actions = self._cease(2, "shut down by the operator")
        self._timers.clear()
        return actions

    def open(self) -> None:
        self._shut = False
        self._down_until = 0.0
        self._wait = FIRST_WAIT
        if self.config.dials and self.state is State.IDLE:
            self._timers["dial"] = self._clock()

    def sending(self) -> None:
        """An UPDATE is being written."""
        if self.state is State.ESTABLISHED:
            self._sent_something()
            self._timers["stuck"] = self._clock() + 2 * self.hold_time

    def sent(self) -> None:
        """The connection has taken it."""
        self._timers.pop("stuck", None)

    # How the rows are done

    def _opened(self, message: Open) -> list[Action]:
        """T6 and T7: the checks of Section 3.5, in their order."""
        config = self.config
        if message.domain != config.neighbor:
            return self._refuse(2, 2, f"expected {config.neighbor}")
        if (config.role, message.role) not in FITTING_ROLES:
            return self._refuse(2, 11, "the roles do not fit")
        if message.hold_time < LOWEST_HOLD_TIME:
            return self._refuse(2, 6, f"the hold time is at least {LOWEST_HOLD_TIME} s")
        self.hold_time = min(config.hold_time, message.hold_time)
        self._enter(State.OPEN_CONFIRM, hold=self.hold_time)
        return [Send(Keepalive())]

    def _updated(self, update: Update | UnusableRoute) -> list[Action]:
        """T12 and T16."""
        self._timers["hold"] = self._clock() + self.hold_time
        self._routes.difference_update(update.withdrawn)
        if isinstance(update, UnusableRoute):
            self._routes.discard(update.capability)
        elif update.route:
            self._routes.add(update.route.capability)
        if len(self._routes) > self.config.max_routes:
            self._down_until = self._clock() + PENALTY
            return self._refuse(6, 1, f"more than {self.config.max_routes} routes")
        return [Deliver(update)]

    def _refuse(self, code: int, subcode: int, text: str) -> list[Action]:
        return self._end(
            Close(f"notification {code}/{subcode} sent: {text}"), Notification(code, subcode, text)
        )

    def _cease(self, subcode: int, text: str) -> list[Action]:
        match self.state:
            case State.IDLE:
                return []
            case State.CONNECT:
                return self._end(Close(text))
        return self._refuse(6, subcode, text)

    def _end(self, end: Close | Reset, last: Notification | None = None) -> list[Action]:
        """Back to IDLE, from where a dialer tries again after a while."""
        actions: list[Action] = [Send(last)] if last else []
        actions.append(end)
        if self.state is State.ESTABLISHED:
            actions.append(SessionDown(end.why))
            if self._clock() - self.since >= STABLE_TIME:
                self._wait = FIRST_WAIT
        self._enter(State.IDLE)
        if self.config.dials:
            wait = self._wait * (0.75 + 0.25 * self._jitter())
            self._timers["dial"] = max(self._clock() + wait, self._down_until)
            self._wait = min(self._wait * 2, LONGEST_WAIT)
        return actions

    def _enter(self, state: State, **timers: float) -> None:
        now = self._clock()
        self.state, self.since = state, now
        self._timers = {name: now + seconds for name, seconds in timers.items()}

    def _sent_something(self) -> None:
        self._timers["keepalive"] = self._clock() + self._third()

    def _third(self) -> float:
        return self.hold_time / 3
