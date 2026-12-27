"""Phase 13: the documents and the Internet-Draft, and then every earlier phase once more."""

from __future__ import annotations

import re
import subprocess
import sys

from abr import ROOT
from abr.checks import p10
from abr.checks.common import ci_run, tested
from abr.checks.report import Check


def draft() -> tuple[bool, str]:
    """kramdown-rfc has no exit code for a missing reference, it only prints lines with stars."""
    done = subprocess.run(["make", "draft"], capture_output=True, text=True, cwd=ROOT)
    said = (done.stdout + done.stderr).splitlines()
    wrong = [line for line in said if re.search(r"^\*\*|(Error|Warning):", line)]
    if done.returncode or wrong:
        return False, (wrong or said)[-1]
    return True, "text and HTML built, 0 errors"


def numbers() -> tuple[bool, str]:
    good, said = p10.source()
    return good, "README results table equals REPORT.md" if good else said


def ci() -> tuple[bool, str]:
    jobs = {job["name"]: job["conclusion"] for job in ci_run()["jobs"]}
    bad = [f"{name} {result}" for name, result in jobs.items() if result != "success"]
    return not bad, ", ".join(bad) or "last run on main succeeded, all jobs"


def earlier() -> tuple[bool, str]:
    """Each in a process of its own: what a phase has started ends with it."""
    commands = {f"p{n}": [sys.executable, "-m", "abr.checks", f"p{n}"] for n in range(13)}
    bad = [phase for phase, command in commands.items() if subprocess.run(command).returncode]
    return not bad, f"{' '.join(bad)} failed" if bad else "p0 to p12 pass"


CHECKS: list[Check] = [
    ("draft.build", draft),
    (
        "draft.numbers",
        tested(
            "all codes, sizes and limits in the draft equal those in the code",
            test_documents="a_text_has_the_codes_and_limits_of_the_code "
            "a_text_has_the_reasons_and_the_errors_of_the_code "
            "a_text_has_the_notifications_that_the_code_sends "
            "the_fields_in_a_text_add_up_to_the_messages_of_the_code "
            "a_text_has_the_test_vectors",
        ),
    ),
    (
        "docs.links",
        tested(
            "every relative link in README.md and docs/ exists",
            test_documents="every_relative_link_of_a_page_leads_somewhere",
        ),
    ),
    ("docs.numbers", numbers),
    (
        "docs.style",
        tested(
            "no em dash, en dash or double hyphen as punctuation, no emojis",
            test_documents="a_page_has_no_dashes_and_no_emojis",
        ),
    ),
    (
        "hygiene",
        tested(
            "nothing private is tracked, no real addresses outside the documentation ranges",
            test_hygiene="no_private_or_generated_file_is_tracked "
            "no_tracked_file_contains_a_private_key_or_an_api_key "
            "no_tracked_file_names_a_real_address",
        ),
    ),
    ("ci", ci),
    ("check-all", earlier),
]
