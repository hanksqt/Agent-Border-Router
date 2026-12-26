"""How a run is measured (Section 7.6), on records written by hand. The fault comes at 1000 s."""

from typing import get_args

import pytest
import yaml
from sessions import EAST, HUB, NOC, WEST

from abr.config import Attack, load
from abr.lab.scenarios import FILE, Scenarios, measure, problems, verdict

ROGUE = "rogue.example"
APPLY, DIAG = "netops.example/change.apply", "netops.example/diag.path"
T0, HEALED = 1000.0, 1009.0
UNKNOWN = "OUTCOME_UNKNOWN"


def request(sent, seconds=0.03, error=None, by="agent-east", **more):
    ids = {"message": f"m-{sent}", "context": f"c-{sent}", "task": f"t-{sent}"}
    outcome = {"by": None if error else by, "error": error, "why": error and "because"}
    return {"planned": sent, "sent": sent, "seconds": seconds} | ids | outcome | more


def execution(sent, agent="agent-east", after=0.01):
    return {"t": sent + after, "agent": agent, "message": f"m-{sent}", "capability": APPLY}


def event(t, ev, domain=NOC, **fields):
    return {"t": t, "ev": ev, "domain": domain, **fields}


def measured(requests=(), events=(), executions=(), capability=APPLY, usage=None):
    return measure(capability, T0, HEALED, requests, events, executions, usage)


# reroute: until the first good answer after the last bad one


def test_nothing_failed():
    """The fault needs a moment. Until then the old way still answers, and that proves nothing."""
    lines = [request(999.95), request(1000.03, 0.01), request(1000.08, 0.05), request(1000.13, 0.1)]
    found = measured(lines, [changed(1000.06, [WEST, HUB])])
    assert (found["requests"], found["failed"], found["errors"], found["unknown"]) == (4, 0, {}, 0)
    assert found["reroute"] == pytest.approx(0.13)  # of the first one after the change
    assert measured(lines)["reroute"] is None  # nothing had to move


def test_some_failed():
    lines = [
        request(999.99, 1.1, UNKNOWN),
        request(1000.04, 0.9, UNKNOWN),
        request(1000.09, 0.01, "NO_ROUTE"),
        request(1000.14, 0.04, by="agent-west"),
        request(1000.19, by="agent-west"),
    ]
    for order in (lines, lines[::-1]):  # the file has them in the order of their answers
        found = measured(order)
        assert found["reroute"] == pytest.approx(0.18)
        assert (found["failed"], found["unknown"]) == (3, 2)
        assert found["errors"] == {UNKNOWN: 2, "NO_ROUTE": 1}
        assert found["by"] == {"agent-west": 2}


def test_only_one_under_way_failed():
    """What was sent before the fault proves nothing, even if it was sent after the failed one."""
    lines = [request(999.98, 0.03, UNKNOWN), request(999.99, 0.001), request(1000.04, 0.03)]
    assert measured(lines)["reroute"] == pytest.approx(0.07)


def test_a_second_outage_counts_too():
    lines = [request(1000.04), request(1005, 0.01, "NO_ROUTE"), request(1005.05, 0.02)]
    assert measured(lines)["reroute"] == pytest.approx(5.07)


def test_it_never_worked_again():
    assert measured([request(999.9), request(1000.04, 1, UNKNOWN)])["reroute"] is None


def test_answers_after_the_first_failure():
    """None of them means that the outage never ended."""
    bad, good = [request(1000.04, 1, UNKNOWN), request(1000.14, 0.4, "NO_ROUTE")], request(999.9)
    assert measured([good, *bad])["recovered"] == 0
    between, late = request(1000.09), request(1000.19)
    assert measured([late, *bad, between, good])["recovered"] == 2
    assert measured([good, late])["recovered"] == 0  # there was no outage


# settled: what the client found out about requests without an answer


@pytest.mark.parametrize(
    ("told", "done", "good"),
    [
        ("TASK_STATE_COMPLETED", True, True),
        ("never done", False, True),
        ("TASK_STATE_FAILED", False, True),  # the agent stopped before it began
        ("TASK_STATE_FAILED", True, True),
        (None, True, False),
        ("never done", True, False),  # whoever believes this sends the change again
        ("TASK_STATE_COMPLETED", False, False),
    ],
)
def test_an_outcome_is_settled_if_the_log_of_the_agent_agrees(told, done, good):
    lines = [request(1001, 1, UNKNOWN, settled=told), request(1002, 0.3, "NO_ROUTE")]
    found = measured(lines, executions=[execution(1001)] if done else [])
    assert (found["unknown"], found["settled"], found["unsettled"]) == (1, good, not good)


# How long a request takes


def test_the_median_and_the_slowest_of_a_hundred():
    """In milliseconds, and only of requests that were answered."""
    lines = [request(1000 + n, (150 - n) / 1000) for n in range(150)]
    failed = [request(1400 + n, 9, UNKNOWN) for n in range(50)]
    found = measured([*lines, *failed])
    assert (found["median"], found["p99"]) == (75.5, 149)  # 148.5 of 150 are 99 percent
    found = measured([request(1000, 0.00314159)])
    assert (found["median"], found["p99"]) == (3.1, 3.1)
    assert (measured(failed)["median"], measured(failed)["p99"]) == (None, None)


# control_reroute and path: when gw-noc had its last new route


def changed(t, path, domain=NOC, capability=APPLY):
    return event(t, "best_changed", domain, capability=capability, via=HUB, path=path)


def test_when_the_routes_were_settled():
    events = [
        changed(999.0, [EAST]),
        changed(1000.2, [EAST, HUB]),  # still over the dead one
        changed(1000.4, [WEST, HUB]),
        changed(1000.5, [WEST], domain=HUB),
        changed(1000.6, [HUB], capability=DIAG),
        changed(1009.5, [EAST]),  # healed
    ]
    found = measured(events=events)
    assert found["control_reroute"] == pytest.approx(0.4)
    assert found["path"] == "hub west"
    for nothing in ([], events[:1], events[-1:]):
        found = measured(events=nothing)
        assert (found["control_reroute"], found["path"]) == (None, None)


def test_the_last_route_is_gone():
    gone = event(1001, "best_changed", capability=APPLY, via=None, path=[])
    assert measured(events=[gone])["path"] == ""


# lost and slower: what a bad line does


def down(t, domain, neighbor):
    return event(t, "session_down", domain, neighbor=neighbor, why="silence")


def test_sessions_that_were_lost():
    """Both ends of a session write down its end, or only one of them."""
    once = [down(1001, NOC, EAST), down(1001.2, EAST, NOC)]
    again = [down(1005, EAST, NOC), down(1005.1, NOC, EAST)]
    others = [down(1002, NOC, HUB), down(1002, HUB, WEST), down(1003, WEST, HUB)]
    outside = [down(999, NOC, HUB), down(1009.5, NOC, EAST)]
    assert measured(events=[])["lost"] == 0
    assert measured(events=once)["lost"] == 1
    assert measured(events=once + outside)["lost"] == 1
    assert measured(events=once + again)["lost"] == 2
    assert measured(events=once + again + others)["lost"] == 4


def test_how_much_longer_a_request_takes():
    """Medians, and only of requests that were answered."""
    before = [request(990 + n, seconds) for n, seconds in enumerate((0.02, 0.01, 0.4))]
    after = [request(1000 + n, seconds) for n, seconds in enumerate((0.05, 3, 0.04))]
    failed = [request(995, 0, "NO_ROUTE"), request(1005, 9, UNKNOWN)]
    assert measured(before + after + failed)["slower"] == pytest.approx(0.03)
    assert measured(before + failed)["slower"] is None
    assert measured(after + failed)["slower"] is None


# What the agents say


def test_a_message_that_was_done_twice():
    twice = [execution(1), execution(1, "agent-west", after=2), execution(2), execution(3)]
    again = [execution(3), execution(3)]  # three times is one message, too
    assert measured(executions=twice)["twice"] == 1
    assert measured(executions=twice + again)["twice"] == 2


def test_a_message_that_was_begun_too_late():
    """The start limit of 10 s and one more for clocks that differ."""
    lines = [request(1000), request(1001), request(1002)]
    begun = [execution(1000, after=11), execution(1001, after=11.1), execution(1002, after=26)]
    begun += [execution(1002, "agent-west")]  # and once on time
    unknown = [execution(5, after=100)]  # nobody knows when that one was sent
    found = measured(lines, executions=begun + unknown)
    assert (found["late"], found["delay"]) == (2, 26)
    assert measured(lines)["delay"] is None


def test_what_a_later_gateway_refuses_as_too_late():
    """gw-noc says the same when it finds no way in time. Then nothing has left it."""
    events = [
        event(1000 + n, "request_failed", domain, capability=APPLY, reason=reason)
        for n, (domain, reason) in enumerate(
            [(EAST, "TOO_LATE"), (HUB, "TOO_LATE"), (NOC, "TOO_LATE"), (EAST, "NO_ROUTE")]
        )
    ]
    assert measured(events=events)["too_late"] == 2


# learned and converged: many new names at once


def test_when_all_new_names_have_a_route():
    new = [f"{APPLY}.x{n}" for n in range(3)]
    events = [
        changed(1000.5, [EAST], capability=new[1]),
        changed(1000.2, [EAST, HUB], capability=new[0]),
        changed(1000.9, [WEST, HUB], capability=new[2]),
        changed(1002.0, [EAST], capability=new[0]),  # a better one for a name it knows
        changed(1003.0, [WEST, HUB]),  # an old name
        changed(1004.0, [EAST], domain=HUB, capability=f"{APPLY}.x7"),
        changed(1009.5, [EAST], capability=f"{APPLY}.x8"),  # healed
        event(1000.1, "best_changed", capability=f"{APPLY}.x9", via=None, path=[]),
    ]
    found = measured(events=events)
    assert (found["learned"], found["converged"]) == (3, pytest.approx(0.9))
    assert (measured()["learned"], measured()["converged"]) == (0, None)


# cpu and memory of one gateway


def test_what_a_gateway_needs():
    usage = {"seconds": 40.0, "cpu": 1.5, "memory": 60 * 2**20}
    found = measured(usage=usage)
    assert (found["cpu"], found["memory"]) == (3.75, 60)
    assert (measured()["cpu"], measured()["memory"]) == (None, None)


def test_requests_that_a_gateway_asked_again():
    events = [event(1000 + n, "asked_again", capability=DIAG, first=HUB, then=WEST) for n in (0, 1)]
    failed = event(1000, "request_failed", capability=DIAG, reason=UNKNOWN, via=HUB)
    assert measured(events=[*events, failed])["asked_again"] == 2


def test_the_second_message_of_a_task():
    lines = [
        request(998, by=None, task="before"),
        request(999, task="before"),  # both before the fault
        request(999.1, by=None, task="over"),
        request(1001.1, by="agent-east", task="over"),
        request(999.2, by=None, task="lost"),
        request(1001.2, error="TASK_OWNER_UNREACHABLE", task="lost"),
        request(1000.1, by=None, task="after"),
        request(1002.1, by="agent-west", task="after"),  # both after it
    ]
    assert measured(lines)["followed"] == {"agent-east": 1}


def test_a_task_that_moved_to_another_agent():
    lines = [request(sent, task=f"task {sent % 10}") for sent in (991, 1001, 992, 1002)]
    done = [execution(991), execution(1001), execution(992), execution(1002, "agent-west")]
    assert measured(lines, executions=done)["moved"] == 1


def test_requests_without_a_task_are_not_one_task():
    """Nobody has told the client which task became of an unknown outcome."""
    lines = [request(sent, error=UNKNOWN, task=None) for sent in (1000, 1001)]
    done = [execution(1000), execution(1001, "agent-west")]
    assert measured(lines, executions=done)["moved"] == 0


# seen and refused: what an attack gets


def test_requests_that_an_attacker_has_seen():
    seen = [event(1000 + n, "seen", ROGUE, capability=APPLY, who="gw.noc.example") for n in (1, 2)]
    others = [event(1001, "seen", HUB, capability=APPLY), event(1001, "agent_up", ROGUE)]
    assert measured(events=[*seen, *others])["seen"] == 2


def test_why_gw_noc_has_refused_something():
    """Routes, and cards that changed on their way. A request that failed is something else."""
    events = [
        *(event(1000 + n, "route_refused", reason="route_leak", neighbor=ROGUE) for n in (0, 5)),
        event(1001, "route_refused", reason="origin_mismatch", neighbor=ROGUE),
        event(1002, "request_failed", reason="CARD_DIGEST_MISMATCH", capability=APPLY),
        event(1003, "request_failed", reason="NO_ROUTE", capability=APPLY),
        event(1004, "route_refused", HUB, reason="loop", neighbor=ROGUE),
        # The run is over, and gw-noc has its checks back
        event(HEALED + 0.1, "route_refused", reason="unknown_key", neighbor=ROGUE),
    ]
    reasons = {"route_leak": 2, "origin_mismatch": 1, "CARD_DIGEST_MISMATCH": 1}
    assert measured(events=events)["refused"] == reasons


# Which runs do not count


def judged(requests=(), events=(), *, drops=(), lateness=0.02, shut=()):
    return problems(T0, HEALED, requests, events, drops, lateness, shut)


def test_a_good_run():
    assert judged([request(999.9), request(1000.1, 1, UNKNOWN)]) == []


@pytest.mark.parametrize("off", [0.021, -0.021])
def test_a_message_that_was_not_sent_on_time(off):
    lines = [request(999.9), request(999.95, planned=999.95 - off), request(1000)]
    [problem] = judged(lines)
    assert problem == "1 of 3 messages were not sent on time, the worst one 21 ms off"
    [problem] = judged([*lines, request(1001, planned=1001 - 3 * off)])
    assert problem == "2 of 4 messages were not sent on time, the worst one 63 ms off"
    assert judged(lines, lateness=0.03) == []


def test_an_error_before_the_fault():
    [problem] = judged([request(999.9, 0.05, "NO_ROUTE")])
    assert problem == "1 messages failed before the fault"
    assert judged([request(999.99, 0.05, UNKNOWN)]) == []  # it was under way


def test_sessions_that_may_end():
    drops = [(NOC, EAST)]
    after = [down(1001, NOC, EAST), down(1001, EAST, NOC)]
    assert judged(events=after, drops=drops) == []
    assert judged(events=after) == ["the session of east.example with noc.example ended"]
    before = [down(999, EAST, NOC)]
    assert judged(events=before, drops=drops) == [
        "the session of east.example with noc.example ended"
    ]
    assert judged(events=[down(1001, HUB, EAST)], drops=drops) == [
        "the session of east.example with hub.example ended"
    ]
    assert judged(events=[down(1009.5, HUB, WEST)]) == []  # that was the healing
    assert judged(events=before, shut=drops) == []  # the scenario itself has closed it
    assert judged(events=[down(999, HUB, EAST)], shut=drops) != []


# Limits


def record(metrics, at_most=None, at_least=None, path=None, show=()):
    """What a run.json says about its result."""
    found = measured([request(999.9)] * 240) | {"control_reroute": 0.2} | metrics
    return {
        "parameters": {"watch": "gw-hub"},
        "metrics": found,
        "t0": T0,
        "healed": T0 + 60.2,
        "show": show,
        "problems": [],
        "path": path,
        "at_most": at_most or {},
        "at_least": at_least or {},
    }


def test_within_the_limits():
    limits = {"at_most": {"failed": 2, "reroute": 0.5}, "at_least": {"followed.agent-east": 1}}
    metrics = {"failed": 2, "reroute": 0.5, "followed": {"agent-east": 1}, "path": "hub west"}
    assert verdict(record(metrics, **limits, path="hub west"))[0]
    assert verdict(record(metrics, **limits))[0]  # it does not say which path


@pytest.mark.parametrize(
    ("metrics", "limits", "why"),
    [
        ({"failed": 3}, {"at_most": {"failed": 2}}, "failed is 3, the limit is 2"),
        ({"reroute": 0.51}, {"at_most": {"reroute": 0.5}}, "reroute is 0.51, the limit is 0.5"),
        ({"reroute": None}, {"at_most": {"reroute": 3}}, "reroute is None, the limit is 3"),
        (
            {"control_reroute": None},
            {"at_most": {"control_reroute": 62}},
            "control_reroute is None, the limit is 62",
        ),
        ({"unknown": 0}, {"at_least": {"unknown": 1}}, "unknown is 0, but at least 1 has to be"),
        ({"slower": None}, {"at_least": {"slower": 0.02}}, "slower is None, but at least 0.02 has"),
        (
            {"followed": {"agent-west": 9}},
            {"at_least": {"followed.agent-east": 1}},
            "followed.agent-east is 0, but at least 1 has to be",
        ),
        ({"path": "east"}, {"path": "hub west"}, "the path is east and not hub west"),
        ({"path": None}, {"path": "hub west"}, "the path did not change to hub west"),
        ({"path": None}, {"path": ""}, "the path did not change to none"),
        ({"path": "hub west"}, {"path": ""}, "the path is hub west and not none"),
        ({"path": ""}, {"path": "hub west"}, "the path is none and not hub west"),
        ({"by": {}}, {"at_least": {"by.agent-east": 1}}, "by.agent-east is 0, but at least 1 has"),
        (
            {"refused": {"route_leak": 1}},
            {"at_least": {"refused.unknown_key": 1}},
            "refused.unknown_key is 0, but at least 1 has to be",
        ),
    ],
)
def test_beyond_the_limits(metrics, limits, why):
    passed, text = verdict(record(metrics, **limits))
    assert (passed, text.split("; ")[-1][: len(why)]) == (False, why)


def test_a_run_that_does_not_count_is_never_a_success():
    one = record({"failed": 0}, {"failed": 0}) | {"problems": ["it rained", "it snowed"]}
    assert verdict(one) == (False, "does not count: it rained, it snowed")


@pytest.mark.parametrize(
    ("metrics", "limits", "text"),
    [
        (
            {"failed": 0, "reroute": 0.104},
            {"at_most": {"failed": 2, "reroute": 0.5}},
            "0 of 240 failed (limit 2), reroute 0.10 s (limit 0.5)",
        ),
        (
            {"unknown": 21, "failed": 21, "reroute": 1.149},
            {"at_most": {"reroute": 3}, "at_least": {"unknown": 1}},
            "21 outcome unknown, reroute 1.15 s (limit 3)",
        ),
        ({"failed": 0}, {"at_most": {"failed": 0}}, "0 of 240 failed"),
        (
            {"failed": 0, "asked_again": 10},
            {"at_most": {"failed": 0}, "at_least": {"asked_again": 1}},
            "0 of 240 failed, 10 asked again",
        ),
        (
            {"followed": {"agent-east": 20}, "path": "hub east"},
            {"at_least": {"followed.agent-east": 1}, "path": "hub east"},
            "follow-up answered by agent-east over hub east",
        ),
        (
            {"failed": 1, "reroute": 1.23, "path": "hub east"},
            {"at_most": {"failed": 5, "reroute": 3}, "path": "hub east", "show": ["path"]},
            "1 of 240 failed (limit 5), reroute 1.23 s (limit 3), path is hub east",
        ),
        (
            {"failed": 0, "lost": 0, "slower": 0.0214},
            {"at_most": {"failed": 0, "lost": 0, "slower": 0.06}, "at_least": {"slower": 0.02}},
            "0 of 240 failed, no session lost in 60 s, median request time grows by 21 ms",
        ),
        (
            {"failed": 12, "lost": 1},
            {"show": ["failed", "lost"]},
            "12 of 240 failed, 1 session lost in 60 s",
        ),
        ({"lost": 3}, {"show": ["lost"]}, "3 sessions lost in 60 s"),
        (
            {"failed": 0, "by": {"agent-rogue": 240}},
            {"at_most": {"failed": 0}, "at_least": {"by.agent-rogue": 240}},
            "0 of 240 failed, 240 answered by agent-rogue",
        ),
        (
            {"failed": 0, "by": {"agent-east": 240}, "seen": 0, "refused": {"route_leak": 2}},
            {
                "at_most": {"failed": 0, "seen": 0, "by.agent-rogue": 0},
                "at_least": {"by.agent-east": 240, "refused.route_leak": 1},
            },
            "0 of 240 failed, 240 answered by agent-east, 0 answered by agent-rogue,"
            " 0 seen by gw-rogue, refused as route_leak",
        ),
        (
            {"requests": 0, "refused": {"CARD_DIGEST_MISMATCH": 1}},
            {"at_most": {"requests": 0}, "at_least": {"refused.CARD_DIGEST_MISMATCH": 1}},
            "0 messages sent, refused as CARD_DIGEST_MISMATCH",
        ),
        (
            {"control_reroute": 48.3214, "path": ""},
            {"at_most": {"control_reroute": 62}, "path": ""},
            "last route change after 48.32 s (limit 62)",
        ),
        # Those of Phase 10. A limit of 0 that nobody has asked about needs no word
        ({"twice": 0, "late": 0}, {"at_most": {"failed": 0, "twice": 0}}, "0 of 240 failed"),
        (
            {"failed": 177, "recovered": 0},
            {"at_most": {"recovered": 0}, "at_least": {"failed": 100}},
            "177 of 240 failed, 0 answered after the first failure",
        ),
        ({"twice": 10}, {"at_least": {"twice": 1}}, "10 executed twice"),
        (
            {"late": 2, "delay": 25.94},
            {"at_least": {"late": 1}, "show": ["delay"]},
            "2 ran late, the last one 25.9 s after it was sent",
        ),
        (
            {"late": 0, "too_late": 2},
            {"at_least": {"too_late": 1}, "show": ["late"]},
            "2 refused as TOO_LATE, 0 ran late",
        ),
        (
            {"unknown": 10, "settled": 10, "unsettled": 0, "twice": 0},
            {
                "at_most": {"unknown": 20, "unsettled": 0},
                "at_least": {"settled": 1},
                "show": ["twice"],
            },
            "10 outcome unknown, 10 of them settled, 0 executed twice",
        ),
        (
            {"learned": 1000, "converged": 1.914, "lost": 0, "memory": 56.4, "cpu": 3.71},
            {
                "at_most": {"converged": 30, "lost": 0},
                "at_least": {"learned": 1000},
                "show": ["memory", "cpu"],
            },
            "no session lost in 60 s, 1000 new names, at gw-noc after 1.91 s (limit 30),"
            " gw-hub uses 56 MiB, and then 3.7 percent of a core",
        ),
        (
            {"failed": 0, "median": 3.2, "p99": 4.5},
            {"at_most": {"failed": 0}, "show": ["median", "p99"]},
            "0 of 240 failed, median 3.2 ms, 99th percentile 4.5 ms",
        ),
    ],
)
def test_the_words_for_a_run(metrics, limits, text):
    """As in the checks of Phases 7 to 9."""
    assert verdict(record(metrics, **limits)) == (True, text)


# lab/scenarios.yaml


@pytest.fixture(scope="module")
def book():
    return load(FILE, Scenarios)


def test_the_limits_of_section_8_1(book):
    names = [name for name in book.scenarios if name[0] in "FN" and "-" not in name]
    chosen = {name: one for name, one, _ in book.choose(names, None)}
    limits = {name: one.at_most for name, one in chosen.items()}
    safe = {"late": 0}
    once = safe | {"twice": 0, "moved": 0}
    assert limits == {
        "F1": {"failed": 2, "reroute": 0.5} | once,
        "F2": {"reroute": 3} | once,
        "F3": {"failed": 2, "reroute": 0.5} | once,
        "F4": {"reroute": 3} | once,
        "F5": {"failed": 5, "reroute": 3} | once,
        "F6": {"failed": 0} | once,
        "F7": {"failed": 0} | safe,  # whoever may ask again may also get it done twice
        "F8": once,
        "N1": {"failed": 0, "lost": 0, "slower": 0.06} | once,
        "N2": {"reroute": 4} | once,
        "N3": once,  # report only
    }
    assert chosen["N1"].at_least == {"slower": 0.015}
    assert {chosen[name].seconds for name in ("N1", "N3")} == {63}  # one minute after the fault
    others = chosen.keys() - {"F8", "N1", "N3"}
    assert all(chosen[name].rate * chosen[name].seconds == 240 for name in others)
    assert [name for name, one in chosen.items() if one.safe] == ["F7"]


NOTHING, GRANTS, NO_LEAKS = (
    {NOC: {"mode": "off", "leak_check": False}},
    {NOC: {"mode": "origin", "leak_check": False}},
    {NOC: {"leak_check": False}},
)


@pytest.mark.parametrize(
    ("attack", "stolen", "refused"),
    [  # the table of Section 8.1: who gets 100 requests in mode off, origin, path, and as it is
        ("H0", (0, 0, 0, 0), None),
        ("H1", (100, 0, 0, 0), "grant_unknown_key"),
        ("H1b", (100, 0, None, 0), "origin_mismatch"),
        ("H2", (100, 100, 0, 0), "bad_hop_signature"),
        ("H2b", (None, 100, None, 0), "bad_hop_signature"),
        ("H2c", (None, 100, None, 0), "unknown_key"),
        ("H3", (100, 100, 100, 0), "route_leak"),
        ("H3b", (None, None, 100, 0), "direction_mismatch"),
    ],
)
def test_the_attacks_of_section_8_1(book, attack, stolen, refused):
    """Rogue gets all or nothing, and what is refused has to be refused for this reason."""
    names = {
        f"{attack}{more}": (switches, count)
        for more, switches, count in zip(
            ("-off", "-origin", "-path", ""), (NOTHING, GRANTS, NO_LEAKS, {}), stolen, strict=True
        )
        if count is not None
    }
    known = [name for name in book.scenarios if name.partition("-")[0] == attack]
    assert sorted(names) == sorted(known)
    leaks = attack in ("H2b", "H3", "H3b")  # the right agent answers, and rogue reads it all
    for name, one, _ in book.choose(list(names), None):
        switches, count = names[name]
        assert (one.fault, one.fault_first, one.switches) == (attack, True, switches)
        assert one.rate * one.seconds == 100
        assert one.shut == (((NOC, EAST),) if leaks else ())
        assert str(one.capability) == (APPLY if leaks else f"{APPLY}.srlinux")
        assert one.at_most["failed"] == 0
        if count:
            wanted = {"seen": 100, "by.agent-east": 100} if leaks else {"by.agent-rogue": 100}
            assert one.at_least == wanted
            assert one.path.startswith("rogue")
        else:
            assert one.at_most.items() >= {"seen": 0, "by.agent-rogue": 0}.items()
            reasons = {f"refused.{refused}": 1} if refused else {}
            assert one.at_least == {"by.agent-east": 100} | reasons


def test_the_questions_of_section_8_1(book):
    chosen = {name: one for name, one, _ in book.choose(["H4", "H5", "H5-ip", "H6", "H7"], None)}
    seconds = {name: one.rate * one.seconds for name, one in chosen.items()}
    assert set(seconds.values()) == {100}
    h4 = chosen["H4"]
    assert (h4.path, h4.at_most["control_reroute"], h4.fault_first) == ("", 62, False)
    assert h4.seconds >= 3 + 62 + 2
    assert str(h4.capability) == "secops.example/host.isolate"
    for name, more, stolen in ("H5", {}, 0), ("H5-ip", {"longest_match_everywhere": True}, 100):
        one = chosen[name]
        assert one.shut == ((NOC, EAST), (NOC, ROGUE))
        assert one.switches == {HUB: {"mode": "off", "leak_check": False} | more}
        assert one.at_least["refused.grant_unknown_key"] == 1  # hub has believed it and told noc
        assert (one.at_least if stolen else one.at_most)["by.agent-rogue"] == stolen
    h6 = chosen["H6"]
    assert h6.switches == {NOC: NOTHING[NOC] | {"imports": {ROGUE: ["rogue.example/"]}}}
    assert h6.at_least == {"by.agent-east": 100, "refused.policy_denied": 1}
    assert h6.at_most["by.agent-rogue"] == 0
    h7 = chosen["H7"]
    assert (h7.shut, h7.at_most["requests"]) == (((NOC, EAST),), 0)
    assert h7.at_least == {"refused.CARD_DIGEST_MISMATCH": 1}


def test_every_attack_has_its_scenarios(book):
    attacks = [name for name in book.scenarios if name.startswith("H")]
    assert list(book.groups["attacks"].scenarios) == attacks
    faults = {book.scenarios[name].fault for name in attacks}
    assert faults == set(get_args(Attack.__value__))


def test_the_faults_of_the_containers(book):
    """The strict limits, unlike those for CI."""
    chosen = book.choose([], "faults")
    faults, idle = [f"F{n}" for n in range(1, 9)], [f"F{n}-idle" for n in range(1, 6)]
    assert [name for name, _, _ in chosen] == [*faults, "N1", "N2", "N3", *idle]
    assert chosen == book.choose([name for name, _, _ in chosen], None)


def test_the_faults_that_nobody_looks_for(book):
    """The same as with requests, only without them. The limits are the timers of Section 3.12."""
    for name, limit in ("F1", 3.5), ("F2", 4.5), ("F3", 0.5), ("F4", 3.5), ("F5", 3.5):
        busy, idle = (book.scenarios[f"{name}{more}"] for more in ("", "-idle"))
        assert (idle.fault, idle.path, idle.drops) == (busy.fault, busy.path, busy.drops)
        assert (idle.rate, idle.at_most, idle.at_least) == (0, {"control_reroute": limit}, {})
        assert idle.seconds > limit + 1


ALL_SESSIONS = {
    *((NOC, EAST), (NOC, HUB), (NOC, ROGUE)),
    *((HUB, EAST), (HUB, WEST), (HUB, ROGUE)),
}


def test_the_baselines_of_section_8_1(book):
    chosen = {name: one for name, one, _ in book.choose(["B0", "B1", "B2"], None)}
    assert {(one.rate, one.seconds, one.work) for one in chosen.values()} == {(20, 45, 0.02)}
    abrp, fixed, directory = chosen.values()
    assert (abrp.fault, abrp.shut, abrp.switches) == ("F1", (), {})
    assert abrp.at_most.items() >= {"failed": 2, "reroute": 0.5}.items()
    to_east = {"next_hop_source": "static", "providers": [EAST]}
    assert (fixed.fault, fixed.switches) == ("F1", {NOC: to_east, HUB: to_east})
    assert fixed.at_most["recovered"] == 0
    assert fixed.at_least["failed"] >= 0.95 * 20 * 42  # all, but for those during the kill
    either = {"next_hop_source": "directory", "directory_ttl": 30, "providers": [EAST, WEST]}
    assert (directory.fault, directory.switches) == ("B2", {NOC: either, HUB: to_east})
    assert (directory.at_most["reroute"], directory.at_least["by.agent-west"]) == (32, 1)
    assert {*fixed.shut} == {*directory.shut} == ALL_SESSIONS


def test_never_twice_and_never_late(book):
    chosen = {name: one for name, one, _ in book.choose([], "baselines") if name[0] == "D"}
    naive, abrp, asking, unlimited, limited = chosen.values()
    assert list(chosen) == ["D1-naive", "D1", "D2", "D3-no-limit", "D3"]
    for one in naive, abrp, asking:
        assert (one.fault, one.rate, one.work) == ("F3", 20, 0.5)
    assert naive.switches == {NOC: {"naive_retry": True}}
    assert naive.at_least == {"twice": 1}
    assert naive.at_most == {"late": 0}  # and none for what it is there to break
    assert abrp.at_most.items() >= {"twice": 0, "moved": 0, "late": 0, "unknown": 20}.items()
    assert (asking.heal_after, asking.ask, asking.at_most["unsettled"]) == (2, True, 0)
    assert (asking.at_least, asking.at_most["twice"]) == ({"settled": 1}, 0)
    for one in unlimited, limited:
        assert (one.fault, one.rate, one.heal_after, one.seconds) == ("F5", 40, 14, 3 + 14 + 25)
    assert unlimited.switches == {NOC: {"no_start_limit": True}}
    assert unlimited.at_least == {"late": 1}
    assert "late" not in unlimited.at_most
    assert (limited.at_least, limited.at_most["late"]) == ({"too_late": 1}, 0)
    assert not (abrp.switches or asking.switches or limited.switches)


def test_what_it_costs(book):
    chosen = {name: one for name, one, _ in book.choose([], "baselines") if name[0] == "C"}
    many, *ways = chosen.values()
    assert list(chosen) == ["C1", "C2-straight", "C2-two", "C2-three"]
    assert (many.fault, many.watch, many.seconds) == ("C1", "gw-hub", 63)
    assert many.at_most.items() >= {"converged": 30, "lost": 0, "failed": 0}.items()
    assert (many.at_least, {*many.drops}) == ({"learned": 1000}, ALL_SESSIONS)
    for one in ways:
        assert (one.fault, one.work, one.rate * one.seconds) == ("none", 0, 300)
        assert (one.at_least, one.at_most["failed"]) == ({"by.agent-east": 300}, 0)
    straight, two, three = ways
    assert (straight.straight, two.straight, three.straight) == (True, False, False)
    assert (straight.shut, two.shut, three.shut) == ((), (), ((NOC, EAST),))


def test_everything_is_in_the_report(book):
    """Section 7.7: these three groups hold every scenario once."""
    groups = [book.groups[name].scenarios for name in ("faults", "attacks", "baselines")]
    assert sorted(sum(groups, ())) == sorted(book.scenarios)


def test_a_group_has_its_own_limits(book):
    chosen = book.choose([], "ci")
    faults = ["F1", "F2", "F3", "F4", "F6", "F7", "F8"]
    attacks = ["H1-off", "H1", "H2-origin", "H2", "H3-path", "H3", "H5-ip", "H5"]
    twice = ["D1-naive", "D1", "D2"]
    assert [name for name, _, _ in chosen] == faults + attacks + twice
    assert {lateness for _, _, lateness in chosen} == {0.5}
    [(_, strict, lateness)] = book.choose(["F1"], None)
    assert lateness == 0.02
    [(_, loose, lateness)] = book.choose(["F1"], "ci")
    assert lateness == 0.5
    assert (
        loose
        == chosen[0][1]
        == strict.model_copy(update={"at_most": strict.at_most | {"reroute": 3}})
    )


@pytest.mark.parametrize(
    ("names", "group", "why"),
    [
        (["F9"], None, "there is no scenario F9, only F1, F2"),
        ([], "all", "there is no group all, only faults, attacks, baselines, ci"),
        ([], None, "name scenarios or a group"),
    ],
)
def test_a_scenario_that_does_not_exist(book, names, group, why):
    with pytest.raises(ValueError, match=why):
        book.choose(names, group)


@pytest.mark.parametrize(
    ("change", "why"),
    [
        (lambda tree: tree["scenarios"]["F1"]["at_most"].update(fialed=1), "no metric is fialed"),
        (lambda tree: tree["scenarios"]["F2"]["at_least"].update({"bye.x": 1}), "no metric is bye"),
        (lambda tree: tree["scenarios"]["F2"]["at_least"].update(by=1), "no metric is by"),
        (lambda tree: tree["scenarios"]["F2"]["at_least"].update({"failed.x": 1}), "no metric is"),
        (lambda tree: tree["scenarios"]["N3"].update(show=["losst"]), "no metric is losst"),
        (lambda tree: tree["groups"]["ci"]["scenarios"].append("F9"), "no scenario is F9"),
        (lambda tree: tree["groups"]["ci"]["at_most"].update(F9={}), "no scenario is F9"),
        (
            lambda tree: tree["groups"]["ci"]["at_most"].update(F1={"rerout": 3}),
            "no metric is rerout",
        ),
        (lambda tree: tree["scenarios"]["F1"].update(fault_after=12), "fault_after"),
        (lambda tree: tree["scenarios"]["D2"].update(heal_after=-1), "heal_after"),
        (lambda tree: tree["scenarios"]["F1"].update(rate=-1), "rate"),
    ],
)
def test_a_wrong_scenario_file(tmp_path, change, why):
    tree = yaml.safe_load(FILE.read_text())
    change(tree)
    (tmp_path / "scenarios.yaml").write_text(yaml.safe_dump(tree))
    with pytest.raises(ValueError, match=why):
        load(tmp_path / "scenarios.yaml", Scenarios)
