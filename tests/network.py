"""Routing cores with a fake clock, and a small network that joins them by queues."""

from vectors import KEYS, PRIVATE

from abr.core.checks import CoreConfig, Policy
from abr.core.rib import RoutingCore

NOC, EAST, WEST, HUB, ROGUE = (f"{n}.example" for n in ("noc", "east", "west", "hub", "rogue"))
START = 1_800_000_000.0


class Clock:
    """Stands still until a test moves it."""

    def __init__(self):
        self.wall, self.steady = START, 0.0

    def time(self):
        return self.wall

    def monotonic(self):
        return self.steady

    def advance(self, seconds):
        self.wall += seconds
        self.steady += seconds


class Log:
    """An event log in memory."""

    def __init__(self):
        self.events = []

    def write(self, ev, **fields):
        self.events.append({"ev": ev, **fields})

    def of(self, ev):
        return [event for event in self.events if event["ev"] == ev]


def make_core(domain, neighbors, *, keys=KEYS, **settings):
    """A routing core that takes and tells everything. `neighbors` has our role to each of them."""
    policies = {
        name: role if isinstance(role, Policy) else Policy(role, ("*",), ("*",))
        for name, role in neighbors.items()
    }
    config = CoreConfig(domain, PRIVATE[domain], policies, **settings)
    clock, log = Clock(), Log()
    core = RoutingCore(config, keys, clock, log)
    core.clock, core.log = clock, log
    return core
