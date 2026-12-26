"""What we tell a neighbor, and when (Sections 3.15 and 3.17)."""

from dataclasses import replace

import pytest
from network import EAST, HUB, NOC, ROGUE, WEST, make_core
from vectors import AT_HUB, AT_NOC, KEYS, ORIGIN

from abr.core.checks import Mode, Policy
from abr.crypto import path
from abr.names import Capability
from abr.wire.messages import Direction, Hop, Role, Route, Update

APPLY = Capability.parse("netops.example/change.apply")
DIAG = Capability.parse("netops.example/diag.path")
LOOKUP = Capability.parse("secops.example/ioc.lookup")
CUSTOMER, PEER, PROVIDER = Role.PROVIDER, Role.PEER, Role.CUSTOMER  # what they are to us
END_OF_RIB = Update()


def core_with(**neighbors):
    """noc with these neighbors, all of them connected. Nothing it hears has to be signed."""
    everybody = {f"{name}.example": role for name, role in neighbors.items()}
    core = make_core(NOC, everybody, mode=Mode.OFF, leak_check=False)
    for domain in everybody:
        core.neighbor_up(domain)
    return core


def tell(core, *path, name=APPLY, issued=ORIGIN.issued):
    hops = tuple(Hop(f"{domain}.example", 0, bytes(8), bytes(64)) for domain in path)
    route = Route(name, replace(ORIGIN, issued=issued), hops, b"")
    core.received(f"{path[-1]}.example", Update(route=route))


def all_updates(core, domain):
    """Everything this neighbor gets now, until the core has nothing left to say."""
    return list(iter(lambda: core.next_update(domain), None))


def told(core, domain):
    """The same without End-of-RIB: a name with its path, or None for a withdrawal."""
    news = {}
    for update in all_updates(core, domain):
        news.update(dict.fromkeys(update.withdrawn))
        if update.route:
            hops = [hop.domain.removesuffix(".example") for hop in update.route.path]
            news[update.route.capability] = hops
    return news


# The table of 3.15: where the best route came from, and who may hear about it
TABLE = [
    ("local", CUSTOMER, True),
    ("local", PEER, True),
    ("local", PROVIDER, True),
    (CUSTOMER, CUSTOMER, True),
    (CUSTOMER, PEER, True),
    (CUSTOMER, PROVIDER, True),
    (PEER, CUSTOMER, True),
    (PEER, PEER, False),
    (PEER, PROVIDER, False),
    (PROVIDER, CUSTOMER, True),
    (PROVIDER, PEER, False),
    (PROVIDER, PROVIDER, False),
]


@pytest.mark.parametrize(("source", "target", "allowed"), TABLE)
def test_who_hears_about_which_route(source, target, allowed):
    core = core_with(west=target, east=CUSTOMER if source == "local" else source)
    if source == "local":
        core.local_up(APPLY, b"", False, bytes(32))
        expected = ["noc"]
    else:
        tell(core, "east")
        expected = ["east", "noc"]
    assert told(core, WEST) == ({APPLY: expected} if allowed else {})


@pytest.mark.parametrize(
    ("exports", "names"),
    [
        ((), set()),
        (("*",), {APPLY, DIAG, LOOKUP}),
        (("netops.example/",), {APPLY, DIAG}),
        (("netops.example/change", "secops.example/"), {APPLY, LOOKUP}),
    ],
)
def test_only_what_is_on_the_export_list_is_told(exports, names):
    core = core_with(east=CUSTOMER, west=Policy(CUSTOMER, exports=exports))
    for name in (APPLY, DIAG, LOOKUP):
        tell(core, "east", name=name)
    assert set(told(core, WEST)) == names


def test_a_route_is_not_told_to_a_domain_in_its_path():
    core = core_with(east=CUSTOMER, west=CUSTOMER, hub=CUSTOMER)
    tell(core, "west", "x", "east")
    assert told(core, WEST) == {}
    assert told(core, EAST) == {}
    assert told(core, HUB) == {APPLY: ["west", "x", "east", "noc"]}


def test_a_route_with_16_hops_is_used_but_not_passed_on():
    core = core_with(east=CUSTOMER, west=CUSTOMER)
    tell(core, *(f"d{number}" for number in range(14)), "east")
    assert len(told(core, WEST)[APPLY]) == 16
    tell(core, *(f"d{number}" for number in range(15)), "east")
    assert core.best_exact(APPLY).via == EAST
    assert told(core, WEST) == {APPLY: None}


def test_hub_sends_noc_exactly_the_message_of_the_test_vector():
    hub = make_core(HUB, {EAST: CUSTOMER, NOC: CUSTOMER})
    hub.neighbor_up(EAST)
    hub.neighbor_up(NOC)
    hub.received(EAST, Update(route=AT_HUB))
    assert all_updates(hub, NOC) == [Update(route=AT_NOC), END_OF_RIB]


@pytest.mark.parametrize(
    ("target", "direction"),
    [(CUSTOMER, Direction.DOWN), (PEER, Direction.LATERAL), (PROVIDER, Direction.UP)],
)
def test_our_hop_says_where_it_went_and_is_signed_for_that_neighbor(target, direction):
    core = make_core(NOC, {WEST: target, ROGUE: target})
    core.local_up(APPLY, b"", False, bytes(32))
    core.neighbor_up(WEST)
    route = core.next_update(WEST).route
    assert route.path[-1].direction == direction
    assert path.check(route, WEST, KEYS) is None
    assert path.check(route, ROGUE, KEYS) is not None


# When


def test_ten_changes_while_the_connection_is_busy_give_one_message():
    core = core_with(east=CUSTOMER, west=CUSTOMER)
    assert all_updates(core, WEST) == [END_OF_RIB]
    for number in range(10):
        tell(core, f"d{number}", "east")
    [update] = all_updates(core, WEST)
    assert [hop.domain for hop in update.route.path] == ["d9.example", EAST, NOC]


def test_a_change_and_back_again_gives_no_message():
    core = core_with(east=CUSTOMER, west=CUSTOMER)
    tell(core, "east")
    told(core, WEST)
    core.received(EAST, Update(withdrawn=(APPLY,)))
    tell(core, "east")
    assert all_updates(core, WEST) == []


def test_the_first_full_table_comes_in_order_and_ends_with_end_of_rib():
    core = make_core(NOC, {WEST: CUSTOMER})
    for name in (LOOKUP, APPLY, DIAG):
        core.local_up(name, b"", False, bytes(32))
    core.neighbor_up(WEST)
    first = all_updates(core, WEST)
    assert [update.route.capability for update in first[:-1]] == [APPLY, DIAG, LOOKUP]
    assert first[-1] == END_OF_RIB
    core.local_down(DIAG)
    assert all_updates(core, WEST) == [Update(withdrawn=(DIAG,))]


def test_a_neighbor_that_comes_back_hears_everything_again():
    core = core_with(east=CUSTOMER, west=CUSTOMER)
    tell(core, "east")
    before = all_updates(core, WEST)
    core.neighbor_down(WEST)
    assert core.next_update(WEST) is None
    core.neighbor_up(WEST)
    assert all_updates(core, WEST) == before
    assert len(before) == 2


def test_a_withdrawal_goes_only_to_those_who_know_the_route():
    core = core_with(east=PEER, west=CUSTOMER, hub=PROVIDER)
    tell(core, "east")
    assert told(core, WEST) == {APPLY: ["east", "noc"]}
    assert told(core, HUB) == {}
    core.received(EAST, Update(withdrawn=(APPLY,)))
    assert told(core, WEST) == {APPLY: None}
    assert told(core, HUB) == {}


def test_a_route_that_comes_back_after_its_withdrawal_is_told_again():
    core = core_with(east=CUSTOMER, west=CUSTOMER)
    tell(core, "east")
    assert told(core, WEST) == {APPLY: ["east", "noc"]}
    core.received(EAST, Update(withdrawn=(APPLY,)))
    assert told(core, WEST) == {APPLY: None}
    tell(core, "east")
    assert told(core, WEST) == {APPLY: ["east", "noc"]}


def test_the_next_best_route_replaces_the_old_one_without_a_withdrawal():
    core = core_with(east=CUSTOMER, hub=CUSTOMER, west=CUSTOMER)
    tell(core, "east")
    tell(core, "x", "hub")
    told(core, WEST)
    core.received(EAST, Update(withdrawn=(APPLY,)))
    [update] = all_updates(core, WEST)
    assert (update.withdrawn, update.route.path[0].domain) == ((), "x.example")


def test_a_refresh_is_passed_on():
    core = core_with(east=CUSTOMER, west=CUSTOMER)
    tell(core, "east")
    told(core, WEST)
    core.clock.advance(20)
    tell(core, "east", issued=ORIGIN.issued + 20_000)
    [update] = all_updates(core, WEST)
    assert update.route.origin.issued == ORIGIN.issued + 20_000


def test_everybody_with_a_session_is_called_in_order_when_there_may_be_news():
    core = make_core(NOC, {EAST: CUSTOMER, WEST: CUSTOMER, HUB: PROVIDER})
    called = []
    core.on_change = called.append
    core.neighbor_up(WEST)
    assert called == [WEST]
    core.neighbor_up(EAST)
    called.clear()
    core.local_up(APPLY, b"", False, bytes(32))
    assert called == [EAST, WEST]
    called.clear()
    core.received(EAST, Update(withdrawn=(DIAG,)))
    assert called == []
