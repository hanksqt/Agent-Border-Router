"""Routing cores with a fake clock, and a small network that joins them by queues."""

from collections import defaultdict, deque

from vectors import PRIVATE

from abr.core.checks import CoreConfig, Policy
from abr.core.rib import RoutingCore
from abr.crypto.grant import Grant, issue
from abr.crypto.keys import KeyStore, private_from_seed, public_bytes
from abr.names import Capability
from abr.wire.codec import UnusableRoute, decode, encode
from abr.wire.messages import Role

NOC, EAST, WEST, HUB, ROGUE = (f"{n}.example" for n in ("noc", "east", "west", "hub", "rogue"))
START = 1_800_000_000.0

OWNERS = {
    "netops.example": PRIVATE["netops.example"],
    "secops.example": private_from_seed(bytes([0x12]) * 32),
}
KEYS = KeyStore(
    domains={name: [public_bytes(PRIVATE[name])] for name in (NOC, EAST, WEST, HUB, ROGUE)},
    anchors={name: [public_bytes(key)] for name, key in OWNERS.items()},
)


def granted(name, origin, max_extra=0):
    """A grant that lasts longer than any test."""
    grant = Grant(
        1, int(START) - 1000, int(START) + 10**6, name.namespace, name.name, max_extra, origin
    )
    return issue(OWNERS[name.namespace], grant)


def relationships(providers, peers=()):
    """What every domain is to each of its neighbors. A provider comes before its customer."""
    roles = defaultdict(dict)
    for provider, customer in providers:
        roles[provider][customer] = Role.PROVIDER
        roles[customer][provider] = Role.CUSTOMER
    for one, other in peers:
        roles[one][other] = roles[other][one] = Role.PEER
    return dict(roles)


# Section 4.3. Rogue has an empty export list there, so it stays silent
LAB = relationships(
    [(HUB, NOC), (HUB, EAST), (HUB, WEST), (HUB, ROGUE)], [(EAST, NOC), (NOC, ROGUE)]
)
LAB[ROGUE] = {neighbor: Policy(role, ("*",)) for neighbor, role in LAB[ROGUE].items()}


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


def make_core(domain, neighbors, *, clock=None, **settings):
    """A routing core that takes and tells everything. `neighbors` has our role to each of them."""
    policies = {
        name: role if isinstance(role, Policy) else Policy(role, ("*",), ("*",))
        for name, role in neighbors.items()
    }
    config = CoreConfig(domain, PRIVATE[domain], policies, **settings)
    clock, log = clock or Clock(), Log()
    core = RoutingCore(config, KEYS, clock, log)
    core.config, core.clock, core.log = config, clock, log
    return core


class Network:
    """One core per domain. A message waits in the queue of its direction until it is delivered."""

    def __init__(self, roles, **settings):
        self.clock = Clock()
        self.cores = {
            domain: make_core(domain, neighbors, clock=self.clock, **settings)
            for domain, neighbors in roles.items()
        }
        self.links = sorted({tuple(sorted((a, b))) for a in roles for b in roles[a]})
        self.queues = {}  # (from, to): octets on their way, while the session is up
        self.swallowed = set()  # directions in which withdrawals get lost

    def __getitem__(self, domain):
        return self.cores[domain]

    def connect(self, *links):
        for link in links or self.links:
            for a, b in (link, link[::-1]):
                self.queues[a, b] = deque()
                self.cores[a].neighbor_up(b)

    def cut(self, one, other):
        for a, b in ((one, other), (other, one)):
            del self.queues[a, b]
            self.cores[a].neighbor_down(b)

    def write(self, a, b):
        """The next message from a to b goes on its way. False if there is none."""
        update = self.cores[a].next_update(b)
        if update and not (update.withdrawn and (a, b) in self.swallowed):
            self.queues[a, b].append(encode(update))
        return update is not None

    def deliver(self, a, b):
        try:
            self.cores[b].received(a, decode(self.queues[a, b].popleft()))
        except UnusableRoute as error:
            self.cores[b].unusable(a, error)

    def settle(self, limit=20_000):
        """Until nobody has anything to say. The number of messages that took."""
        count = 0
        while True:
            for way in self.queues:
                while self.write(*way):
                    pass
            waiting = [way for way, queue in self.queues.items() for _ in queue]
            if not waiting:
                return count
            for way in waiting:
                self.deliver(*way)
            count += len(waiting)
            assert count <= limit, "the routes never settle"

    def tick(self, seconds=1):
        """Time passes, one second at a time."""
        for _ in range(seconds):
            self.clock.advance(1)
            for core in self.cores.values():
                core.tick()
            self.settle()


def offer(core, domain, name, *, safe=False, max_extra=0):
    """An agent of this domain comes up."""
    name = Capability.parse(name) if isinstance(name, str) else name
    core.local_up(name, granted(name, domain, max_extra), safe, bytes(32))
