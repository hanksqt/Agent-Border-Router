"""Real routing cores on real sessions: do the two halves of a gateway fit together?"""

from network import make_core, offer, relationships
from sessions import EAST, HUB, NOC, Gateway, until

from abr.names import Capability
from abr.session.fsm import State

ROLES = relationships([(HUB, EAST), (HUB, NOC)])
NAMES = [Capability.parse(f"netops.example/n{number}") for number in range(1001)]


def gateway(certificates, domain):
    return Gateway(certificates, domain, ROLES[domain], core=make_core(domain, ROLES[domain]))


async def test_a_route_crosses_two_sessions_and_so_does_its_withdrawal(certificates):
    async with (
        gateway(certificates, HUB) as hub,
        gateway(certificates, EAST) as east,
        gateway(certificates, NOC) as noc,
    ):
        offer(east.core, EAST, NAMES[0])
        await until(lambda: noc.core.best_exact(NAMES[0]))
        assert noc.core.best_exact(NAMES[0]).path == [EAST, HUB]
        east.core.local_down(NAMES[0])
        await until(lambda: not noc.core.best_exact(NAMES[0]))
        assert hub.core.best_exact(NAMES[0]) is None
        assert [g.core.log.of("route_refused") for g in (hub, east, noc)] == [[], [], []]


async def test_route_1001_ends_the_session_with_6_1(certificates):
    async with gateway(certificates, HUB) as hub, gateway(certificates, EAST) as east:
        for name in NAMES[:1000]:
            offer(east.core, EAST, name)
        await until(lambda: all(hub.core.best_exact(name) for name in NAMES[:1000]))
        assert hub.events("session_down") == []
        offer(east.core, EAST, NAMES[1000])
        await until(lambda: east.events("session_down"))
        assert "6/1" in east.events("session_down")[0]["why"]
        assert not any(hub.core.best_exact(name) for name in NAMES)
        assert hub.manager.state(EAST) is State.IDLE
