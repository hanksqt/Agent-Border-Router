"""Phase 10: numbers with something to compare them to, in a report made from run records.

It runs nothing. Five runs of every scenario take more than an hour, and `make scenarios` writes
them down. These checks judge the runs that REPORT.md is made of.
"""

from __future__ import annotations

from functools import cache

from abr import ROOT, RUNS
from abr.checks.common import Verdict
from abr.checks.report import Check
from abr.lab import report
from abr.lab.scenarios import verdict


@cache
def results() -> report.Results:
    return report.collect(RUNS, *report.period(ROOT))


def scenario(name: str, words: str, *metrics: str) -> Verdict:
    """Every run has to be within the limits of its scenario. The words get the medians."""

    def check() -> tuple[bool, str]:
        runs = results().runs[name]
        for one in runs:
            good, said = verdict(one)
            if not good:
                return False, f"{one['run']}: {said}"
        return True, words.format(*(report.spread(runs, metric) for metric in metrics))

    return check


def ways() -> tuple[bool, str]:
    each = [
        scenario("C2-straight", "straight {} ms", "median")(),
        scenario("C2-two", "two gateways {} ms", "median")(),
        scenario("C2-three", "three gateways {} ms (median)", "median")(),
    ]
    return all(good for good, _ in each), ", ".join(said for _, said in each)


def enough() -> tuple[bool, str]:
    """`collect` raises if one of them has fewer."""
    runs = results().runs
    fewest = min(len(found) for found in runs.values())
    return fewest >= report.ENOUGH, (
        f"every scenario has {fewest} valid runs of the current code or more, "
        f"{len(results().counted())} runs of {len(runs)} scenarios"
    )


def source() -> tuple[bool, str]:
    if wrong := report.differences(report.build(results(), ROOT), ROOT):
        return False, f"{', '.join(wrong)}: not what the runs say"
    return True, "every number in REPORT.md and the README table comes from runs/"


CHECKS: list[Check] = [
    (
        "B1",
        scenario(
            "B1",
            "{} of {} requests failed, and {} were answered after the first of them",
            *("failed", "requests", "recovered"),
        ),
    ),
    ("B2", scenario("B2", "outage {} s (limit 32), {} failed", "reroute", "failed")),
    ("D1.naive", scenario("D1-naive", "{} changes executed twice (need at least 1)", "twice")),
    (
        "D1.abrp",
        scenario(
            "D1",
            "{} executed twice, {} outcome unknown (rate x task time = 10, limit 20)",
            *("twice", "unknown"),
        ),
    ),
    (
        "D2",
        scenario(
            "D2",
            "{} of {} unknown outcomes settled, {} executed twice",
            *("settled", "unknown", "twice"),
        ),
    ),
    (
        "D3.no_limit",
        scenario(
            "D3-no-limit",
            "{} abandoned requests ran, the last one {} s after it was sent (need at least 1)",
            *("late", "delay"),
        ),
    ),
    (
        "D3.abrp",
        scenario("D3", "{} ran late, {} refused as TOO_LATE", "late", "too_late"),
    ),
    (
        "C1",
        scenario(
            "C1",
            "{} capabilities at gw-noc after {} s (limit 30), gw-hub uses {} MiB, "
            "refresh costs {} percent of a core, {} sessions lost",
            *("learned", "converged", "memory", "cpu", "lost"),
        ),
    ),
    ("C2", ways),
    ("report.runs", enough),
    ("report.source", source),
]
