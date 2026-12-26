"""Phase 3: sessions over real sockets, with real certificates, clocks and processes."""

from __future__ import annotations

import re
from collections.abc import Callable
from functools import cache

from abr import ROOT
from abr.checks.common import PROBLEMS, find, passed, pytest, side_by_side, tshark
from abr.checks.report import Check

CAPTURE = ROOT / "tests/golden/abrp-tls.pcapng"


def table() -> tuple[bool, str]:
    rows = set(re.findall(r"^\| T(\d+) \|", (ROOT / "PROJECT_SPEC.md").read_text(), re.M))
    output = pytest("-rA", "tests/unit/test_fsm.py")
    tested = set(re.findall(r"^PASSED \S+::test_t(\d+)_", output, re.M))
    return rows == tested, f"{len(rows & tested)} of {len(rows)} rows of Section 3.11 tested"


@cache
def _local() -> dict[str, str | AssertionError]:
    return side_by_side("-m", "local", "tests/local")


def shown(file: str, test: str, detail: str, runs: int = 1) -> Callable[[], tuple[bool, str]]:
    """A check that one test proves. It also needs every other test of the same file to pass."""

    def check() -> tuple[bool, str]:
        results = {node: result for node, result in _local().items() if f"/{file}.py::" in node}
        for result in results.values():
            if isinstance(result, AssertionError):
                raise result
        output = [str(text) for node, text in results.items() if re.search(rf"::{test}\b", node)]
        seconds = find(r" after ([\d.]+) s", "\n".join(output))
        return len(output) == runs, detail.format(seconds)

    return check


def dissector() -> tuple[bool, str]:
    passed("-m", "dissector", "tests/dissector/test_tls.py")
    types = set(tshark(CAPTURE, "-Y", "abrp", "-T", "fields", "-e", "abrp.type").split())
    problems = tshark(CAPTURE, "-Y", PROBLEMS).splitlines()
    detail = f"{len(types)} message types decoded from {CAPTURE.name}, {len(problems)} malformed"
    return len(types) == 4 and not problems, detail


CHECKS: list[Check] = [
    ("fsm.table", table),
    (
        "session.up",
        shown(
            "test_session",
            "test_two_gateways_come_up_and_send_each_other_end_of_rib",
            "east and hub ESTABLISHED after {} s, TLS 1.3, ALPN abrp/1",
        ),
    ),
    (
        "session.role",
        shown(
            "test_session",
            "test_two_providers_do_not_fit_and_say_so_with_2_11",
            "provider with provider refused with 2/11",
        ),
    ),
    (
        "session.domain",
        shown(
            "test_session",
            "test_an_open_with_another_domain_than_the_certificate_is_2_2",
            "certificate says west, OPEN says east, refused with 2/2",
        ),
    ),
    (
        "session.framing",
        shown(
            "test_session",
            "test_a_bad_header_is_answered_with_its_code",
            "bad magic, version, length and type answered with 1/1 1/2 1/3 1/4",
            runs=4,
        ),
    ),
    (
        "session.one_bad_route",
        shown(
            "test_session",
            "test_a_broken_attribute_costs_one_route_and_not_the_session",
            "broken attribute drops one route, session stays up",
        ),
    ),
    (
        "session.replace",
        shown(
            "test_session",
            "test_a_second_connection_replaces_the_first_and_its_routes_stay",
            "a second connection replaces the first, no route is lost afterwards",
        ),
    ),
    (
        "tls.other_ca",
        shown(
            "test_tls",
            "test_a_dialer_with_a_certificate_of_another_ca_only_sees_end_of_file",
            "refused, dialer saw end of file before any message",
        ),
    ),
    (
        "tls.no_certificate",
        shown("test_tls", "test_a_client_without_a_certificate_is_refused", "refused"),
    ),
    (
        "tls.wrong_name",
        shown(
            "test_tls",
            "test_a_neighbor_behind_the_wrong_address_is_refused_by_the_dialer",
            "refused by the dialer",
        ),
    ),
    (
        "tls.wrong_alpn",
        shown(
            "test_tls",
            "test_a_(dialer|listener)_that_offers_another_protocol_is_refused",
            "refused by both sides",
            runs=2,
        ),
    ),
    (
        "timer.hold",
        shown(
            "test_timers",
            "test_a_frozen_neighbor_is_down_after_the_hold_time_and_comes_back",
            "frozen neighbor declared down after {} s (2.0 to 3.5)",
        ),
    ),
    (
        "timer.keepalive",
        shown(
            "test_timers",
            "test_wake_ups_with_nothing_to_send_do_not_starve_the_keepalive",
            "200 wake-ups per second for 5 s with nothing to send, session stays up",
        ),
    ),
    (
        "timer.send_hold",
        shown(
            "test_timers",
            "test_a_neighbor_that_stops_reading_is_dropped_after_the_send_hold_time",
            "neighbor that stops reading dropped after {} s (6.0 to 7.5)",
        ),
    ),
    ("dissector.tls", dissector),
]
