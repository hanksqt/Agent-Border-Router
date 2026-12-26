"""Phase 9: attacks that work while the defense against them is off, and fail when it is on."""

from __future__ import annotations

from abr.checks.common import Verdict, tested
from abr.checks.lab import LabChecks, local_lab
from abr.checks.report import Check
from abr.lab.scenarios import value_of, verdict

checks = LabChecks(local_lab)


def attack(names: str, words: str, metric: str = "by.agent-rogue") -> Verdict:
    """Runs these scenarios. Each has its own limits in lab/scenarios.yaml.

    The words get this metric of each run, how many requests there were, and all reasons.
    """

    def check() -> tuple[bool, str]:
        records = []
        for name in names.split():
            records.append(checks.record(name))
            good, said = verdict(records[-1])
            if not good:
                return False, f"{name}: {said}"
        found = [record["metrics"] for record in records]
        reasons = dict.fromkeys(reason for metrics in found for reason in metrics["refused"])
        values = [value_of(metrics, metric) for metrics in found]
        return True, words.format(*values, n=found[0]["requests"], reasons=", ".join(reasons))

    return check


CHECKS: list[Check] = [
    (
        "attack.guard",
        tested(
            "refused without ABR_LAB=1",
            test_cli="no_attack_outside_the_lab",
            test_config="lab_switches_need_the_lab the_switches_for_attacks",
        ),
    ),
    ("H0", attack("H0-off H0-origin H0", "{0} of {n} at rogue in all three modes", "seen")),
    (
        "H1",
        attack(
            "H1-off H1-origin H1",
            "answered by rogue {0}, {1}, {2} of {n} in mode off, origin, path ({reasons})",
        ),
    ),
    (
        "H1b",
        attack("H1b-off H1b-origin H1b", "answered by rogue {0}, {1}, {2} of {n} ({reasons})"),
    ),
    (
        "H2",
        attack("H2-off H2-origin H2c H2", "answered by rogue {0}, {1}, {3} of {n} ({reasons})"),
    ),
    ("H2b", attack("H2b-origin H2b", "shortened path refused ({reasons})")),
    (
        "H3",
        attack(
            "H3-path H3",
            "seen by rogue {0} of {n} without the leak check, {1} with it ({reasons})",
            "seen",
        ),
    ),
    ("H3b", attack("H3b-path H3b", "refused ({reasons})")),
    ("H4", attack("H4", "hidden withdrawal ends after {0:.0f} s (limit 62)", "control_reroute")),
    (
        "H5",
        attack(
            "H5 H5-ip",
            "answered by rogue {0} of {n} when transits use the exact name, "
            "{1} of {n} with IP style lookup",
        ),
    ),
    (
        "H6",
        attack(
            "H6",
            "answered by rogue {0} of {n} with signature checks off and a strict import list "
            "({reasons})",
        ),
    ),
    ("H7", attack("H7", "changed card refused ({reasons}), {n} requests sent")),
]
