"""Choosing the best route (Section 3.14), and looking it up for a request (Sections 3.19, 3.21)."""

from dataclasses import replace
from itertools import permutations

import pytest
from network import EAST, HUB, NOC, ROGUE, START, WEST, make_core
from vectors import AT_NOC, ORIGIN

from abr.core.checks import Mode, Policy
from abr.names import Capability
from abr.wire.codec import UnusableRoute
from abr.wire.messages import Hop, Role, Route, Update

APPLY = Capability.parse("netops.example/change.apply")
SRLINUX = Capability.parse("netops.example/change.apply.srlinux")
CUSTOMER, PEER, PROVIDER = Role.PROVIDER, Role.PEER, Role.CUSTOMER  # what they are to us


def core_with(**neighbors):
    """noc with neighbors of our choice. Nothing is signed here, that has its own tests."""
    everybody = {f"{name}.example": role for name, role in neighbors.items()}
    core = make_core(NOC, everybody, mode=Mode.OFF, leak_check=False)
    for domain in everybody:
        core.neighbor_up(domain)
    return core


def heard(*path, name=APPLY):
    """An UPDATE with a route that came over these domains, the origin first."""
    hops = tuple(Hop(f"{domain}.example", 0, bytes(8), bytes(64)) for domain in path)
    return Update(route=Route(name, ORIGIN, hops, b""))


def tell(core, *path, name=APPLY):
    core.received(f"{path[-1]}.example", heard(*path, name=name))


def via(core, name=APPLY):
    best = core.best_exact(name)
    return best and best.via


@pytest.mark.parametrize(
    ("better", "worse"), [(CUSTOMER, PEER), (PEER, PROVIDER), (CUSTOMER, PROVIDER)]
)
def test_the_relationship_counts_before_the_length(better, worse):
    core = core_with(west=better, east=worse)
    tell(core, "east")
    tell(core, "x", "y", "west")
    assert via(core) == WEST


def test_among_equals_the_shorter_path_wins_before_the_name():
    core = core_with(east=PEER, west=PEER)
    tell(core, "x", "east")
    tell(core, "west")
    assert via(core) == WEST


def test_among_equals_of_one_length_the_lower_name_wins():
    core = core_with(west=PEER, east=PEER, hub=PEER)
    for domain in ("west", "hub", "east"):
        tell(core, "x", domain)
    assert via(core) == EAST


def test_our_own_agent_beats_every_neighbor():
    core = core_with(east=Policy(CUSTOMER, ("*",), prefer=99))
    tell(core, "east")
    core.local_up(APPLY, b"", False, bytes(32))
    assert via(core) == NOC
    core.local_down(APPLY)
    assert via(core) == EAST


def test_prefer_moves_a_neighbor_up_among_its_equals():
    core = core_with(east=PROVIDER, hub=Policy(PROVIDER, ("*",), prefer=1))
    tell(core, "east")
    tell(core, "x", "y", "hub")
    assert via(core) == HUB


@pytest.mark.parametrize(("better", "worse"), [(CUSTOMER, PEER), (PEER, PROVIDER)])
def test_the_highest_prefer_never_reaches_the_next_kind(better, worse):
    core = core_with(west=better, east=Policy(worse, ("*",), prefer=99))
    tell(core, "east")
    tell(core, "x", "west")
    assert via(core) == WEST


@pytest.mark.parametrize("prefer", [-1, 100])
def test_a_prefer_outside_its_band_is_refused(prefer):
    with pytest.raises(ValueError, match="prefer"):
        Policy(PEER, prefer=prefer)


def test_the_order_of_arrival_does_not_matter():
    routes = [("x", "west"), ("x", "east"), ("hub",), ("x", "y", "rogue")]
    winners = set()
    for order in permutations(routes):
        core = core_with(east=PEER, west=PEER, hub=PROVIDER, rogue=PEER)
        for path in order:
            tell(core, *path)
        winners.add(via(core))
    assert winners == {EAST}


def test_a_refused_route_is_not_used_and_replaces_the_one_before():
    core = core_with(east=PEER, hub=PROVIDER)
    tell(core, "hub")
    tell(core, "east")
    assert via(core) == EAST
    tell(core, "noc", "east")  # our own name is in it
    assert via(core) == HUB
    refused = {"neighbor": EAST, "capability": APPLY, "reason": "loop", "path": [NOC, EAST]}
    assert core.log.of("route_refused") == [{"ev": "route_refused", **refused}]


def test_a_withdrawal_gives_way_to_the_next_best():
    core = core_with(east=PEER, hub=PROVIDER)
    tell(core, "hub")
    tell(core, "east")
    core.received(EAST, Update(withdrawn=(APPLY, SRLINUX)))
    assert via(core) == HUB
    core.received(HUB, Update(withdrawn=(APPLY,)))
    assert via(core) is None


@pytest.mark.parametrize("bad_name", [False, True])
@pytest.mark.parametrize("capability", [APPLY, None])
def test_an_unusable_route_counts_as_a_withdrawal(capability, bad_name):
    core = core_with(east=PEER)
    tell(core, "east")
    tell(core, "east", name=SRLINUX)
    core.unusable(EAST, UnusableRoute(capability, (SRLINUX,), "why", bad_name=bad_name))
    assert via(core) == (None if capability else EAST)
    assert via(core, SRLINUX) is None
    ev = "bad_name" if bad_name else "treat_as_withdraw"
    assert core.log.of(ev) == [{"ev": ev, "neighbor": EAST, "capability": capability, "why": "why"}]


def test_the_end_of_a_session_takes_its_routes_with_it():
    core = core_with(east=PEER, hub=PROVIDER)
    tell(core, "hub")
    tell(core, "east")
    tell(core, "east", name=SRLINUX)
    core.neighbor_down(EAST)
    assert (via(core), via(core, SRLINUX)) == (HUB, None)
    core.neighbor_up(EAST)
    assert via(core) == HUB


def test_a_change_of_the_choice_is_logged_with_neighbor_and_path():
    core = core_with(east=PEER)
    tell(core, "x", "east")
    core.received(EAST, Update(withdrawn=(APPLY,)))
    assert core.log.of("best_changed") == [
        {"ev": "best_changed", "capability": APPLY, "via": EAST, "path": ["x.example", EAST]},
        {"ev": "best_changed", "capability": APPLY, "via": None, "path": []},
    ]


def test_a_refresh_is_used_but_not_logged():
    core = core_with(east=PEER)
    tell(core, "east")
    fresh = heard("east")
    fresh = replace(fresh, route=replace(fresh.route, origin=replace(ORIGIN, lifetime=61)))
    core.received(EAST, fresh)
    assert core.best_exact(APPLY).route == fresh.route
    assert len(core.log.of("best_changed")) == 1


def test_a_bad_signature_is_logged_with_the_domain_at_fault():
    core = make_core(NOC, {HUB: PROVIDER})
    core.neighbor_up(HUB)
    changed = replace(AT_NOC, origin=replace(ORIGIN, card_digest=bytes(32)))
    core.received(HUB, Update(route=changed))
    [event] = core.log.of("route_refused")
    assert (event["reason"], event["who"]) == ("bad_hop_signature", EAST)


# Looking up


def test_a_request_takes_the_longest_name_before_anything_else():
    core = core_with(east=CUSTOMER, hub=PROVIDER)
    tell(core, "east")
    assert core.best_for(SRLINUX).via == EAST
    tell(core, "x", "y", "hub", name=SRLINUX)
    assert core.best_for(SRLINUX).via == HUB
    assert core.best_for(APPLY).via == EAST
    assert core.best_for(Capability.parse("netops.example/change")) is None


def test_a_later_gateway_takes_exactly_the_name():
    core = core_with(east=CUSTOMER)
    tell(core, "east")
    assert core.best_exact(SRLINUX) is None


def test_a_follow_up_goes_to_the_domain_that_owns_the_task():
    core = core_with(east=CUSTOMER, hub=PROVIDER, west=PEER)
    tell(core, "east")
    tell(core, "rogue", "hub")
    tell(core, "rogue", "y", "west")
    assert core.best_to(APPLY, EAST).via == EAST
    assert core.best_to(APPLY, ROGUE).via == WEST
    assert core.best_to(APPLY, NOC) is None
    core.local_up(APPLY, b"", True, bytes(32))
    assert core.best_to(APPLY, NOC).via == NOC
    assert core.best_to(APPLY, EAST).via == EAST


@pytest.mark.parametrize("safe", [True, False])
def test_our_own_route_carries_what_the_agent_said(safe):
    core = core_with(east=CUSTOMER)
    core.local_up(APPLY, b"the grant", safe, b"d" * 32)
    route = core.best_exact(APPLY).route
    assert (route.capability, route.grant, route.path) == (APPLY, b"the grant", ())
    assert (route.origin.issued, route.origin.lifetime) == (int(START * 1000), 60)
    assert (route.origin.safe, route.origin.card_digest) == (safe, b"d" * 32)
