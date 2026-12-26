"""Random messages survive the wire. Damaged octets raise one of the two errors and nothing else."""

from collections import Counter
from random import Random

from damage import damaged
from hypothesis import given, settings
from hypothesis import strategies as st

from abr.names import Capability
from abr.wire.codec import UnusableRoute, WireError, decode, encode
from abr.wire.messages import (
    Direction,
    Hop,
    Keepalive,
    Notification,
    Open,
    Origin,
    Route,
    Update,
)

octet = st.integers(0, 255)
label = st.from_regex(r"[a-z0-9]([a-z0-9-]{0,8}[a-z0-9])?", fullmatch=True) | st.just("a" * 63)
domain = st.lists(label, min_size=2, max_size=4).map(".".join).filter(lambda t: len(t) <= 253)
capability = (
    st.tuples(domain, st.lists(label, min_size=1, max_size=8).map(".".join))
    .map("/".join)
    .filter(lambda text: len(text) <= 255)
    .map(Capability.parse)
)


def octets(count):
    return st.binary(min_size=count, max_size=count)


origin = st.builds(
    Origin, st.integers(0, 2**64 - 1), st.integers(10, 3600), octet, octets(32), octet
)
hop = st.builds(Hop, domain, st.sampled_from(Direction), octets(8), octets(64))
route = st.builds(
    Route,
    capability,
    origin,
    st.lists(hop, min_size=1, max_size=16).map(tuple),
    st.binary(max_size=900),
)
message = st.one_of(
    st.builds(Open, st.integers(0, 0xFFFF), octet, octets(8), domain, st.text(max_size=63)),
    st.builds(Update, st.lists(capability, max_size=8).map(tuple), st.none() | route),
    st.builds(Notification, octet, octet, st.text(max_size=50)),
    st.builds(Keepalive),
)


def test_any_message_survives_encoding_and_decoding():
    seen = Counter()

    @given(message)
    @settings(max_examples=500, deadline=None)
    def survives(sent):
        seen[type(sent).__name__] += 1
        assert decode(encode(sent)) == sent

    survives()
    print(f"{seen.total()} random messages")
    assert seen.total() >= 500
    assert len(seen) == 4


def test_damaged_octets_raise_one_of_the_two_errors_and_nothing_else():
    outcomes = Counter()

    @given(message, st.integers())
    @settings(max_examples=1000, deadline=None)
    def survives(sent, seed):
        whole, random = encode(sent), Random(seed)
        for _ in range(20):
            try:
                read = decode(damaged(whole, random, start=random.choice((0, 8, 8, 8))))
            except (WireError, UnusableRoute) as error:
                outcomes[type(error).__name__] += 1
            else:
                outcomes["accepted"] += 1
                if isinstance(read, Update):  # what we accept we can send on
                    assert decode(encode(read)) == read

    survives()
    print(f"{outcomes.total()} damaged inputs: {dict(outcomes)}")
    assert outcomes.total() >= 20_000
    assert set(outcomes) == {"WireError", "UnusableRoute", "accepted"}
