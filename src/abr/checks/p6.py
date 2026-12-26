"""Phase 6: A2A over gateways, with an unmodified client and unmodified agents."""

from __future__ import annotations

from abr import ROOT
from abr.checks.common import Verdict, local_tests, names
from abr.checks.report import Check
from abr.dataplane.errors import Code

shown = local_tests("test_a2a", "test_admin", "test_agent", "test_gateway", "test_noc")

# The unit tests of the first gateway, and of the ones after it
FIRST, LATER = "test_forward", "test_forward_later"

# How each row of the first table in Section 3.20 begins, and the tests that prove it
ROWS = {
    "No route": (FIRST, "no_route_and_then_there_is_one no_route_at_all"),
    "Connection to the next hop fails": (
        FIRST,
        "a_refused_connection_leads_to_the_next_best_route_at_once every_connection_is_refused",
    ),
    "The next gateway answers `NO_ROUTE`": (
        FIRST,
        "an_error_of_the_next_gateway_is_tried_again and_is_the_answer_in_the_end",
    ),
    "The request was sent, then the connection broke": (
        FIRST,
        "an_unknown_outcome_ends_a_change the_target_is_declared_down_while_a_request_waits",
    ),
    "The next gateway answers `OUTCOME_UNKNOWN`": (
        FIRST,
        "an_unknown_outcome_ends_a_change an_unknown_outcome_of_a_safe_capability_is_tried_again",
    ),
    "A gateway finds that the start limit has passed": (
        FIRST,
        "the_start_limit_passes_while_the_gateway_looks_for_a_way",
    ),
    "The agent answers": (FIRST, "an_answer_of_the_agent_is_final_whatever_it_says"),
}


def missing(file: str, tests: str) -> set[str]:
    """Which of these tests a file does not have. Raises if any test there fails."""
    return {f"test_{test}" for test in tests.split()} - set(names(f"tests/unit/{file}.py"))


def tested(detail: str, **files: str) -> Verdict:
    """A check that unit tests prove."""

    def check() -> tuple[bool, str]:
        gone = {test for file, tests in files.items() for test in missing(file, tests)}
        return not gone, ", ".join([detail, *(f"there is no {test}" for test in sorted(gone))])

    return check


def failures() -> tuple[bool, str]:
    section = (ROOT / "PROJECT_SPEC.md").read_text().partition("\n### 3.20 ")[2]
    table = section.partition("|---|---|---|---|\n")[2].partition("\n\n")[0].splitlines()
    proven = sum(
        row.startswith(f"| {begins}") and not missing(*tests)
        for row, (begins, tests) in zip(table, ROWS.items(), strict=False)
    )
    return proven == len(table) == len(ROWS), f"{proven} of {len(table)} rows of the table in 3.20"


def methods() -> tuple[bool, str]:
    count = names("tests/unit/test_followups.py").count(
        "test_it_goes_to_the_domain_that_has_the_task"
    )
    gone = missing(FIRST, "methods_that_need_no_task what_is_answered_right_here")
    return count == 6 and not gone, (
        f"{count} passed on, push configs {Code.PUSH_NOTIFICATION_NOT_SUPPORTED}, "
        f"extended card {Code.UNSUPPORTED_OPERATION}, unknown {Code.METHOD_NOT_FOUND}"
    )


CHECKS: list[Check] = [
    (
        "a2a.card",
        shown(
            "test_a2a",
            "test_(the_card|a_transit_that_changes_the_card)",
            "digest checked, URL is gw.noc.example, signatures removed",
            runs=2,
        ),
    ),
    (
        "a2a.unary",
        shown(
            "test_a2a",
            "test_one_answer",
            "done by agent-east",
            also=("test_agent", "test_gateway"),
        ),
    ),
    (
        "a2a.stream",
        shown("test_a2a", "test_a_stream", "task, status_update, artifact_update, status_update"),
    ),
    (
        "a2a.follow_up",
        shown(
            "test_a2a",
            "test_a_question_and_the_answer",
            "input required, GetTask, second message, completed",
        ),
    ),
    (
        "a2a.path_change",
        shown(
            "test_a2a",
            "test_the_path_changes_and_the_task_stays",
            "task finished by agent-east after the path became hub east",
        ),
    ),
    ("a2a.owner_gone", shown("test_a2a", "test_the_owner_is_gone", "TASK_OWNER_UNREACHABLE")),
    (
        "a2a.isolation",
        shown(
            "test_a2a",
            "test_two_clients_of_one_domain",
            "noc-guest gets -32001 for noc-ops' task, each lists only its own",
        ),
    ),
    (
        "a2a.restart",
        shown(
            "test_a2a",
            "test_both_gateways_restart",
            "the task can still be named after both gateways restarted",
        ),
    ),
    (
        "a2a.unknown",
        shown(
            "test_a2a",
            "test_asking_after_an_unknown_outcome",
            "after OUTCOME_UNKNOWN the client's own context id leads to the finished task",
            also=("test_noc",),
        ),
    ),
    ("forward.failures", failures),
    (
        "forward.start_limit",
        tested(
            "a request that waited too long gets TOO_LATE and never reaches the agent",
            test_forward_later="after_the_start_limit_nothing_is_passed_on",
            test_exchange="after_the_start_limit_nothing_is_sent "
            "the_clock_is_read_after_the_handshake",
        ),
    ),
    (
        "forward.headers",
        tested(
            "ABRP headers of clients removed except an earlier ABRP-Start-By, "
            "false ABRP-Via refused",
            test_forward="only_these_headers_leave_the_domain "
            "a_client_can_only_shorten_the_start_limit",
            test_forward_later="the_caller_has_to_be_the_last_in_via",
        ),
    ),
    (
        "forward.loop",
        tested("LOOP_DETECTED", test_forward_later="a_request_that_was_here_before"),
    ),
    ("forward.methods", methods),
    (
        "forward.limits",
        tested(
            "a body of 1 MiB plus 1 octet gets 413",
            test_forward="a_body_of_one_mib_and_one_octet_more",
            test_listeners="a_body_without_an_end_does_not_fill_the_memory",
        ),
    ),
    (
        "health.down",
        tested(
            "refused connection counts at once, otherwise 3 failed probes",
            test_health="a_refused_connection_during_a_request_counts_at_once "
            "two_bad_probes_are_no_reason three_bad_probes_and_then_three_good_ones",
        ),
    ),
    (
        "cli.show",
        shown(
            "test_admin",
            "test_the_commands?_(print_what_the_api_says|for_one_route)",
            "summary, routes, route and catalog match the admin API",
            runs=2,
        ),
    ),
]
