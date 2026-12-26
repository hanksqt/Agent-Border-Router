"""The state machine of Section 3.11, one test or more per row, named after the row."""

import pytest
from vectors import AT_HUB, AT_NOC, CHANGE

from abr.names import Capability
from abr.session.fsm import (
    Close,
    Deliver,
    Dial,
    Reset,
    Send,
    SessionConfig,
    SessionDown,
    SessionFsm,
    SessionUp,
    State,
)
from abr.wire.codec import UnusableRoute, WireError
from abr.wire.messages import Keepalive, Notification, Open, Role, Update

EAST, HUB = "east.example", "hub.example"
CONNECTED = [State.OPEN_SENT, State.OPEN_CONFIRM, State.ESTABLISHED]


class Clock:
    now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


def session(clock, me=EAST, state=State.IDLE, *, jitter=lambda: 1.0, **settings):
    """East is hub's customer and dials, because its name sorts first. Hub listens."""
    config = {
        "domain": me,
        "neighbor": HUB if me == EAST else EAST,
        "role": Role.CUSTOMER if me == EAST else Role.PROVIDER,
        "boot_id": bytes(range(8)),
        "software": "abr/0.1.0",
        **settings,
    }
    fsm = SessionFsm(SessionConfig(**config), clock, jitter)
    steps = {
        State.CONNECT: fsm.tick,
        State.OPEN_SENT: fsm.connected,
        State.OPEN_CONFIRM: lambda: fsm.received(open_from(config["neighbor"])),
        State.ESTABLISHED: lambda: fsm.received(Keepalive()),
    }
    for reached, step in steps.items():
        if fsm.state is not state:
            step()
            assert fsm.state is reached or (me == HUB and reached is State.CONNECT)
    return fsm


def open_from(domain, **changes):
    values = {
        "hold_time": 3,
        "role": Role.PROVIDER if domain == HUB else Role.CUSTOMER,
        "boot_id": bytes(8),
        "domain": domain,
    }
    return Open(**(values | changes))


def sent(actions):
    """The code and subcode of the one NOTIFICATION that is sent."""
    (message,) = [action.message for action in actions if isinstance(action, Send)]
    return message.code, message.subcode


def kinds(actions):
    return [type(action) for action in actions]


def test_t1_the_dial_timer_fires_at_once_on_the_side_that_dials(clock):
    fsm = session(clock)
    assert fsm.deadline() == clock.now
    assert fsm.tick() == [Dial()]
    assert fsm.state is State.CONNECT


def test_t2_a_listener_answers_a_connection_with_open(clock):
    fsm = session(clock, HUB)
    assert fsm.deadline() is None
    assert fsm.tick() == []
    assert fsm.accepts()
    assert fsm.connected() == [
        Send(Open(3, Role.PROVIDER, bytes(range(8)), HUB, "abr/0.1.0")),
    ]
    assert fsm.state is State.OPEN_SENT
    assert fsm.deadline() == clock.now + 5


def test_t3_a_connection_from_a_neighbor_that_should_not_dial_is_closed_without_a_message(clock):
    fsm = session(clock)
    assert not fsm.accepts()
    assert kinds(fsm.connected()) == [Close]
    assert fsm.state is State.IDLE


def test_t4_the_side_that_dialed_sends_open(clock):
    fsm = session(clock, state=State.CONNECT)
    assert fsm.connected() == [Send(Open(3, Role.CUSTOMER, bytes(range(8)), EAST, "abr/0.1.0"))]
    assert fsm.state is State.OPEN_SENT
    assert fsm.deadline() == clock.now + 5


def test_t5_every_failed_dial_doubles_the_wait_up_to_five_seconds(clock):
    fsm = session(clock)
    waits = []
    for _ in range(7):
        assert fsm.tick() == [Dial()]
        assert kinds(fsm.closed("refused")) == [Close]
        assert fsm.state is State.IDLE
        waits.append(round(fsm.deadline() - clock.now, 3))
        assert fsm.tick() == []
        clock.now = fsm.deadline()
    assert waits == [0.2, 0.4, 0.8, 1.6, 3.2, 5, 5]


def test_t5_the_wait_is_shortened_by_up_to_a_quarter_at_random(clock):
    fsm = session(clock, state=State.CONNECT, jitter=lambda: 0.0)
    fsm.closed("refused")
    assert fsm.deadline() == pytest.approx(clock.now + 0.15)


def test_t6_a_good_open_is_answered_with_keepalive_and_the_lower_hold_time_wins(clock):
    for offered, settled in ((3, 3), (9, 6)):
        fsm = session(clock, state=State.OPEN_SENT, hold_time=6)
        assert fsm.received(open_from(HUB, hold_time=offered)) == [Send(Keepalive())]
        assert fsm.state is State.OPEN_CONFIRM
        assert fsm.deadline() == clock.now + settled


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        (WireError(2, 1, "octets left over"), (2, 1)),
        (open_from("west.example"), (2, 2)),
        (open_from(HUB, role=Role.CUSTOMER), (2, 11)),
        (open_from(HUB, role=Role.PEER), (2, 11)),
        (open_from(HUB, role=9), (2, 11)),
        (open_from(HUB, hold_time=2), (2, 6)),
        (open_from(HUB, hold_time=0), (2, 6)),
        # Several things wrong: the first check of Section 3.5 decides
        (open_from("west.example", role=Role.PEER, hold_time=0), (2, 2)),
        (open_from(HUB, role=Role.PEER, hold_time=0), (2, 11)),
    ],
)
def test_t7_an_open_that_fails_a_check_is_refused_with_2_and_the_subcode(clock, message, expected):
    fsm = session(clock, state=State.OPEN_SENT)
    actions = fsm.received(message)
    assert kinds(actions) == [Send, Close]
    assert sent(actions) == expected
    assert fsm.state is State.IDLE


@pytest.mark.parametrize(
    ("ours", "theirs", "fits"),
    [
        (Role.PROVIDER, Role.CUSTOMER, True),
        (Role.CUSTOMER, Role.PROVIDER, True),
        (Role.PEER, Role.PEER, True),
        (Role.PROVIDER, Role.PROVIDER, False),
        (Role.CUSTOMER, Role.CUSTOMER, False),
        (Role.PEER, Role.PROVIDER, False),
        (Role.CUSTOMER, Role.PEER, False),
    ],
)
def test_t7_only_provider_with_customer_and_peer_with_peer_fit(clock, ours, theirs, fits):
    fsm = session(clock, state=State.OPEN_SENT, role=ours)
    fsm.received(open_from(HUB, role=theirs))
    assert (fsm.state is State.OPEN_CONFIRM) is fits


@pytest.mark.parametrize(
    "message", [Update(), Keepalive(), UnusableRoute(CHANGE, (), "no PATH")], ids=type
)
def test_t8_anything_before_open_is_5_1(clock, message):
    fsm = session(clock, state=State.OPEN_SENT)
    actions = fsm.received(message)
    assert kinds(actions) == [Send, Close]
    assert sent(actions) == (5, 1)
    assert fsm.state is State.IDLE


def test_t9_the_open_timer_ends_the_wait_with_4_0(clock):
    fsm = session(clock, state=State.OPEN_SENT)
    clock.now += 4.99
    assert fsm.tick() == []
    clock.now += 0.01
    actions = fsm.tick()
    assert kinds(actions) == [Send, Close]
    assert sent(actions) == (4, 0)
    assert fsm.state is State.IDLE


def test_t10_the_first_keepalive_brings_the_session_up(clock):
    fsm = session(clock, state=State.OPEN_CONFIRM)
    clock.now += 0.5
    assert fsm.received(Keepalive()) == [SessionUp(hold=3, seconds=0.5)]
    assert fsm.state is State.ESTABLISHED


@pytest.mark.parametrize(
    "message", [open_from(HUB), Update(), UnusableRoute(CHANGE, (), "no PATH")], ids=type
)
def test_t11_anything_but_keepalive_after_open_is_5_2(clock, message):
    fsm = session(clock, state=State.OPEN_CONFIRM)
    actions = fsm.received(message)
    assert kinds(actions) == [Send, Close]
    assert sent(actions) == (5, 2)
    assert fsm.state is State.IDLE


@pytest.mark.parametrize(
    "message",
    [Update(), Update(route=AT_NOC), UnusableRoute(CHANGE, (), "no PATH")],
    ids=["End-of-RIB", "route", "unusable"],
)
def test_t12_an_update_goes_to_the_core_and_restarts_the_hold_timer(clock, message):
    fsm = session(clock, state=State.ESTABLISHED)
    clock.now += 2.9
    fsm.tick()
    assert fsm.received(message) == [Deliver(message)]
    clock.now += 2.9
    assert kinds(fsm.tick()) == [Send]  # a keepalive, the session is alive
    assert fsm.state is State.ESTABLISHED


def test_t13_a_keepalive_restarts_the_hold_timer(clock):
    fsm = session(clock, state=State.ESTABLISHED)
    for _ in range(5):
        clock.now += 2.9
        assert fsm.received(Keepalive()) == []
    assert fsm.state is State.ESTABLISHED


def test_t14_a_keepalive_is_due_a_third_of_the_hold_time_after_the_last_message(clock):
    fsm = session(clock, state=State.ESTABLISHED, hold_time=3)
    assert fsm.deadline() == clock.now + 1
    clock.now += 0.99
    assert fsm.tick() == []
    clock.now += 0.01
    assert fsm.tick() == [Send(Keepalive())]
    assert fsm.deadline() == clock.now + 1
    assert fsm.tick() == []


def test_t14_an_update_that_was_sent_postpones_the_keepalive(clock):
    fsm = session(clock, state=State.ESTABLISHED)
    clock.now += 0.9
    fsm.sending()
    fsm.sent()
    assert fsm.deadline() == clock.now + 1


def test_t15_a_second_open_in_a_running_session_is_5_3(clock):
    fsm = session(clock, state=State.ESTABLISHED)
    actions = fsm.received(open_from(HUB))
    assert kinds(actions) == [Send, Close, SessionDown]
    assert sent(actions) == (5, 3)
    assert fsm.state is State.IDLE


def routes(count):
    for number in range(count):
        name = Capability.parse(f"netops.example/n{number}")
        yield Update(route=AT_HUB.__class__(name, AT_HUB.origin, AT_HUB.path, AT_HUB.grant))


@pytest.mark.parametrize("me", [EAST, HUB])
def test_t16_one_route_too_many_ends_the_session_for_a_minute(clock, me):
    fsm = session(clock, me, State.ESTABLISHED, max_routes=2)
    first, second, third = routes(3)
    for update in (first, second, first, second):  # known names count once
        assert kinds(fsm.received(update)) == [Deliver]
    actions = fsm.received(third)
    assert kinds(actions) == [Send, Close, SessionDown]
    assert sent(actions) == (6, 1)
    clock.now += 59.9
    assert fsm.tick() == []
    assert not fsm.accepts()
    clock.now += 0.1
    assert (fsm.tick() == [Dial()]) is (me == EAST)
    assert fsm.accepts() is (me == HUB)


def test_t16_a_withdrawn_or_unusable_route_does_not_count(clock):
    fsm = session(clock, state=State.ESTABLISHED, max_routes=1)
    first, second, third = routes(3)
    fsm.received(first)
    fsm.received(Update(withdrawn=(first.route.capability,), route=second.route))
    fsm.received(UnusableRoute(second.route.capability, (), "no PATH"))
    assert kinds(fsm.received(third)) == [Deliver]
    fsm.received(UnusableRoute(None, (third.route.capability,), "bad name", bad_name=True))
    assert kinds(fsm.received(first)) == [Deliver]


@pytest.mark.parametrize(
    ("state", "end"),
    [
        (State.OPEN_CONFIRM, [Send, Reset]),
        (State.ESTABLISHED, [Send, Reset, SessionDown]),
    ],
)
def test_t17_silence_for_the_hold_time_resets_the_connection_with_4_0(clock, state, end):
    fsm = session(clock, state=state)
    clock.now += 2.99
    assert Reset not in kinds(fsm.tick())
    clock.now += 0.01
    actions = fsm.tick()
    assert kinds(actions) == end
    assert sent(actions) == (4, 0)
    assert fsm.state is State.IDLE


def test_t18_a_stuck_write_resets_the_connection_without_a_message(clock):
    fsm = session(clock, state=State.ESTABLISHED)
    fsm.sending()
    for _ in range(5):  # the neighbor still talks, it only stopped reading
        clock.now += 1.1
        assert kinds(fsm.tick()) == [Send]
        fsm.received(Keepalive())
    clock.now += 0.5
    assert kinds(fsm.tick()) == [Reset, SessionDown]
    assert fsm.state is State.IDLE


def test_t18_a_write_that_makes_progress_is_not_stuck(clock):
    fsm = session(clock, state=State.ESTABLISHED)
    for _ in range(5):
        fsm.sending()
        clock.now += 2
        fsm.received(Keepalive())
        fsm.tick()
        fsm.sent()
    for _ in range(9):  # nothing more to write
        clock.now += 0.9
        fsm.received(Keepalive())
        fsm.tick()
    assert fsm.state is State.ESTABLISHED


@pytest.mark.parametrize("state", CONNECTED)
def test_t19_a_notification_closes_the_connection_without_an_answer(clock, state):
    fsm = session(clock, state=state)
    actions = fsm.received(Notification(6, 2, "shut down"))
    assert kinds(actions) == [Close] + [SessionDown] * (state is State.ESTABLISHED)
    assert "6/2" in actions[0].why
    assert "shut down" in actions[0].why
    assert fsm.state is State.IDLE


@pytest.mark.parametrize("state", CONNECTED)
@pytest.mark.parametrize("expected", [(1, 1), (1, 2), (1, 3), (1, 4), (3, 1)])
def test_t20_a_message_that_cannot_be_read_is_answered_with_its_code(clock, state, expected):
    fsm = session(clock, state=state)
    actions = fsm.received(WireError(*expected, "nonsense"))
    assert kinds(actions) == [Send, Close] + [SessionDown] * (state is State.ESTABLISHED)
    assert sent(actions) == expected
    assert fsm.state is State.IDLE


@pytest.mark.parametrize("state", CONNECTED)
def test_t21_a_closed_connection_needs_no_answer(clock, state):
    fsm = session(clock, state=state)
    actions = fsm.closed("end of file")
    assert kinds(actions) == [Close] + [SessionDown] * (state is State.ESTABLISHED)
    assert fsm.state is State.IDLE


@pytest.mark.parametrize(
    ("me", "state"),
    [(EAST, state) for state in State]
    + [(HUB, state) for state in State if state is not State.CONNECT],  # hub never dials
)
def test_t22_a_neighbor_that_is_shut_down_stays_down_until_it_is_opened(clock, me, state):
    fsm = session(clock, me, state)
    actions = fsm.shut()
    if state in CONNECTED:
        assert kinds(actions) == [Send, Close] + [SessionDown] * (state is State.ESTABLISHED)
        assert sent(actions) == (6, 2)
    else:
        assert Send not in kinds(actions)
    assert fsm.state is State.IDLE
    assert fsm.deadline() is None
    assert not fsm.accepts()
    assert kinds(fsm.connected()) == [Close]  # a dial that was under way
    clock.now += 100
    assert fsm.tick() == []
    fsm.open()
    assert (fsm.tick() == [Dial()]) is (me == EAST)
    assert fsm.accepts() is (me == HUB)


@pytest.mark.parametrize("state", CONNECTED)
def test_t23_a_new_connection_replaces_the_old_one(clock, state):
    fsm = session(clock, HUB, state)
    assert fsm.accepts()
    actions = fsm.replaced()
    assert kinds(actions) == [Send, Close] + [SessionDown] * (state is State.ESTABLISHED)
    assert sent(actions) == (6, 7)
    assert kinds(fsm.connected()) == [Send]
    assert fsm.state is State.OPEN_SENT


# What no single row says


def test_a_session_of_ten_seconds_starts_the_waits_again_and_a_shorter_one_does_not(clock):
    for lasted, wait in ((9.9, 1.6), (10, 0.2)):
        fsm = session(clock)
        for _ in range(3):
            clock.now = fsm.deadline()
            fsm.tick()
            fsm.closed("refused")
        clock.now = fsm.deadline()
        fsm.tick()
        fsm.connected()
        fsm.received(open_from(HUB))
        fsm.received(Keepalive())
        clock.now += lasted
        fsm.closed("end of file")
        assert fsm.deadline() - clock.now == pytest.approx(wait)


def test_a_connection_that_ends_before_the_first_message_raises_the_wait_too(clock):
    fsm = session(clock)
    waits = []
    for _ in range(3):
        clock.now = fsm.deadline()
        fsm.tick()
        fsm.connected()
        fsm.closed("end of file")
        waits.append(round(fsm.deadline() - clock.now, 3))
    assert waits == [0.2, 0.4, 0.8]


@pytest.mark.parametrize("me", [EAST, HUB])
def test_whatever_arrives_after_the_end_is_ignored(clock, me):
    fsm = session(clock, me, State.ESTABLISHED)
    fsm.closed("end of file")
    before = fsm.deadline()
    fsm.sent()
    fsm.sending()
    for event in (Update(), Keepalive(), open_from(HUB), WireError(1, 1, "nonsense")):
        assert fsm.received(event) == []
    assert fsm.closed("again") == []
    assert fsm.replaced() == []
    assert (fsm.state, fsm.deadline()) == (State.IDLE, before)


def test_a_second_session_starts_with_an_empty_count_of_routes(clock):
    fsm = session(clock, HUB, State.ESTABLISHED, max_routes=1)
    first, second = routes(2)
    fsm.received(first)
    fsm.closed("end of file")
    fsm.connected()
    fsm.received(open_from(EAST))
    fsm.received(Keepalive())
    assert kinds(fsm.received(second)) == [Deliver]
