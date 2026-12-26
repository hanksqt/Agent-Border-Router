"""The 20 checks of Section 3.13: each code, their order, the three modes and the leak switch."""

from dataclasses import replace
from itertools import combinations

import pytest
from vectors import NAMESPACE, ORIGIN, PRIVATE

from abr.core.checks import Context, CoreConfig, Mode, Policy, allows, judge, outcomes
from abr.core.reasons import Reason
from abr.crypto.grant import Grant, issue
from abr.crypto.keys import KeyStore, private_from_seed, public_bytes
from abr.crypto.path import extend
from abr.names import Capability
from abr.wire.messages import Direction, Role, Route

EAST, WEST, HUB, NOC = "east.example", "west.example", "hub.example", "noc.example"
STRANGER = "stranger.example"  # nobody has a key for it
NOW = 1_800_000_000.0
UP, LATERAL, DOWN = Direction
R = Reason

SECOPS = private_from_seed(bytes([0x12]) * 32)
OTHER = private_from_seed(bytes([0x77]) * 32)  # a key that is in no store
DOMAINS = {name: [public_bytes(PRIVATE[name])] for name in (EAST, WEST, HUB, NOC)}
SECOPS_ANCHOR = {"secops.example": [public_bytes(SECOPS)]}
ANCHORS = {NAMESPACE: [public_bytes(PRIVATE[NAMESPACE])], **SECOPS_ANCHOR}


def build(*faults):
    """A route from east over hub to noc with these faults, its sender, and what noc knows."""
    name = "change.apply.a.b" if R.GRANT_TOO_SPECIFIC in faults else "change.apply.srlinux"
    issued = NOW
    if R.FROM_FUTURE in faults:
        issued = NOW + 5.001
    if R.EXPIRED in faults:
        issued = NOW - 60.001

    grant = Grant(
        serial=1,
        not_before=int(NOW) - 1000,
        not_after=int(NOW) - 1 if R.GRANT_EXPIRED in faults else int(NOW) + 1000,
        namespace="secops.example" if R.GRANT_NAMESPACE in faults else NAMESPACE,
        prefix="diag.path" if R.GRANT_CAPABILITY in faults else "change.apply",
        max_extra=1,
        origin=WEST if R.ORIGIN_MISMATCH in faults else EAST,
    )
    owner = SECOPS if R.GRANT_NAMESPACE in faults else PRIVATE[NAMESPACE]
    blob = issue(OTHER if R.GRANT_UNKNOWN_KEY in faults else owner, grant)
    if R.GRANT_BAD_SIGNATURE in faults:
        blob = blob[:-1] + bytes([blob[-1] ^ 1])
    if R.GRANT_MALFORMED in faults:
        blob = blob[:-1]

    leaked = R.ROUTE_LEAK in faults
    hops = [(EAST, LATERAL if leaked else UP, PRIVATE[EAST])]
    if leaked:
        hops.append((WEST, LATERAL, PRIVATE[WEST]))
    if R.LOOP in faults:
        hops.append((NOC, UP, PRIVATE[NOC]))
    if R.DUPLICATE_DOMAIN in faults:
        hops.append((EAST, UP, PRIVATE[EAST]))
    if R.NO_KEY in faults:
        hops.append((STRANGER, UP, OTHER))
    last = LATERAL if R.DIRECTION_MISMATCH in faults else DOWN
    hops.append((HUB, last, OTHER if R.UNKNOWN_KEY in faults else PRIVATE[HUB]))

    origin = replace(ORIGIN, issued=round(issued * 1000), lifetime=60)
    route = Route(Capability.parse(f"{NAMESPACE}/{name}"), origin, (), blob)
    targets = [domain for domain, _, _ in hops[1:]] + [NOC]
    for (domain, direction, key), target in zip(hops, targets, strict=True):
        route = extend(key, route, domain, direction, target)
    if R.BAD_HOP_SIGNATURE in faults:
        first = replace(route.path[0], signature=bytes(64))
        route = replace(route, path=(first, *route.path[1:]))

    sender = WEST if R.FIRST_HOP_MISMATCH in faults else HUB
    imports = () if R.POLICY_DENIED in faults else ("*",)
    policy = Policy(Role.CUSTOMER, imports=imports)
    config = CoreConfig(NOC, PRIVATE[NOC], {HUB: policy, WEST: policy})
    anchors = SECOPS_ANCHOR if R.NO_TRUST_ANCHOR in faults else ANCHORS
    return route, sender, Context(config, KeyStore(DOMAINS, anchors), NOW)


def verdict(*faults, **settings):
    route, sender, context = build(*faults)
    context = replace(context, config=replace(context.config, **settings))
    return judge(route, sender, context)


AT_FAULT = {R.NO_KEY: STRANGER, R.UNKNOWN_KEY: HUB, R.BAD_HOP_SIGNATURE: EAST}


def test_a_clean_route_passes():
    assert verdict() is None


@pytest.mark.parametrize("reason", Reason)
def test_every_check_refuses_with_its_code(reason):
    assert verdict(reason) == (reason, AT_FAULT.get(reason, ""))


def test_the_codes_stand_in_the_order_of_the_table():
    spec = [
        *("first_hop_mismatch", "loop", "duplicate_domain", "from_future", "expired"),
        *("policy_denied", "grant_malformed", "grant_namespace", "no_trust_anchor"),
        *("grant_unknown_key", "grant_bad_signature", "grant_expired", "grant_capability"),
        *("grant_too_specific", "origin_mismatch", "no_key", "unknown_key", "bad_hop_signature"),
        *("direction_mismatch", "route_leak"),
    ]
    assert list(Reason) == spec


NOT_BOTH = (R.FROM_FUTURE, R.EXPIRED)
PAIRS = [pair for pair in combinations(Reason, 2) if pair != NOT_BOTH]


@pytest.mark.parametrize(("earlier", "later"), PAIRS)
def test_of_two_faults_the_earlier_check_is_reported(earlier, later):
    assert verdict(earlier, later) == (earlier, AT_FAULT.get(earlier, ""))


CODES = list(Reason)
GRANTS, SIGNATURES, SHAPE = set(CODES[6:15]), set(CODES[15:18]), set(CODES[18:])


@pytest.mark.parametrize("reason", Reason)
@pytest.mark.parametrize(
    ("settings", "skipped"),
    [
        ({"mode": Mode.OFF}, GRANTS | SIGNATURES),
        ({"mode": Mode.ORIGIN}, SIGNATURES),
        ({"leak_check": False}, SHAPE),
        ({"mode": Mode.OFF, "leak_check": False}, GRANTS | SIGNATURES | SHAPE),
    ],
    ids=["off", "origin", "no_leak_check", "nothing"],
)
def test_a_switch_skips_its_own_checks_and_no_other(settings, skipped, reason):
    result = verdict(reason, **settings)
    assert result == (None if reason in skipped else (reason, AT_FAULT.get(reason, "")))
    config = CoreConfig(NOC, PRIVATE[NOC], {}, **settings)
    shown = outcomes(result and result[0], config)
    assert {code for code, outcome in shown.items() if outcome == "off"} == skipped


def test_what_became_of_each_check():
    config = CoreConfig(NOC, PRIVATE[NOC], {})
    assert outcomes(None, config) == dict.fromkeys(CODES, "passed")
    shown = outcomes(R.GRANT_TOO_SPECIFIC, config)
    assert list(shown) == CODES
    assert list(shown.values()) == ["passed"] * 13 + ["failed"] + ["not reached"] * 6
    shown = outcomes(R.DIRECTION_MISMATCH, replace(config, mode=Mode.ORIGIN))
    assert list(shown.values()) == ["passed"] * 15 + ["off"] * 3 + ["failed", "not reached"]


@pytest.mark.parametrize(
    ("ahead", "reason"), [(5.0, None), (5.001, R.FROM_FUTURE), (-60.0, None), (-60.001, R.EXPIRED)]
)
def test_the_limits_of_time(ahead, reason):
    route, sender, context = build()
    origin = replace(route.origin, issued=round((NOW + ahead) * 1000))
    # Any change of ORIGIN breaks the signatures, so they are switched off here
    context = replace(context, config=replace(context.config, mode=Mode.ORIGIN))
    result = judge(replace(route, origin=origin), sender, context)
    assert result == (reason and (reason, ""))


@pytest.mark.parametrize(
    ("role", "good"), [(Role.PROVIDER, UP), (Role.PEER, LATERAL), (Role.CUSTOMER, DOWN)]
)
@pytest.mark.parametrize("sent", Direction)
def test_the_last_hop_has_to_fit_our_relationship(role, good, sent):
    route, sender, context = build()
    route = extend(PRIVATE[HUB], replace(route, path=()), HUB, sent, NOC)
    config = replace(context.config, mode=Mode.OFF, neighbors={HUB: Policy(role, ("*",))})
    result = judge(route, sender, replace(context, config=config))
    assert result == (None if sent == good else (R.DIRECTION_MISMATCH, ""))


@pytest.mark.parametrize(
    ("entries", "allowed"),
    [
        ((), False),
        (("*",), True),
        (("netops.example/",), True),
        (("netops.example/change.apply",), True),
        (("netops.example/change",), True),
        (("netops.example/change.apply.srlinux",), False),
        (("netops.example/change.app",), False),
        (("netops.example/diag.path",), False),
        (("netops.example",), False),
        (("ops.example/",), False),
        (("secops.example/", "netops.example/change.apply"), True),
    ],
)
def test_what_a_list_entry_covers(entries, allowed):
    assert allows(entries, Capability.parse("netops.example/change.apply")) is allowed
