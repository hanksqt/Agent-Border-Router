"""Phase 1: names, keys, grants, certificates, and a project that is linted, typed and tested."""

from __future__ import annotations

import re
import subprocess
import tempfile
from pathlib import Path

from cryptography import x509

from abr import ROOT
from abr.checks.common import ci_run, passed
from abr.checks.report import Check
from abr.crypto.grant import Grant, issue
from abr.crypto.keys import private_from_seed
from abr.names import Capability
from abr.pki import create_ca, issue_leaf

SPEC = ROOT / "PROJECT_SPEC.md"
CERTIFICATES = [
    *(f"gw.{name}.example" for name in ("noc", "east", "west", "hub", "rogue")),
    *(f"agent.{name}.example" for name in ("east", "west", "hub", "rogue")),
    *("noc-ops.noc.example", "noc-guest.noc.example"),
]


def lint() -> tuple[bool, str]:
    done = subprocess.run(["make", "lint"], capture_output=True, text=True, cwd=ROOT)
    if done.returncode != 0:
        return False, (done.stdout + done.stderr)[-300:]
    return True, "ruff and mypy clean"


def tests() -> tuple[bool, str]:
    return True, f"{passed()} passed"


def names() -> tuple[bool, str]:
    passed("tests/unit/test_names.py")
    rows = re.findall(r"^\| `(\S+/\S+)` \| `(\S+/\S+)` \| (Yes|No)\b", SPEC.read_text(), re.M)
    same = all(
        Capability.parse(a).covers(Capability.parse(b)) == (answer == "Yes")
        for a, b, answer in rows
    )
    return len(rows) == 4 and same, (
        "valid and invalid names of tests/unit/test_names.py, "
        f"covers() {'equals' if same else 'DIFFERS from'} the table in 3.2"
    )


def vector() -> tuple[bool, str]:
    block = re.search(r"The first UPDATE in full:\n\n```\n(.*?)```", SPEC.read_text(), re.S)
    update = bytes.fromhex("".join(block.group(1).split())) if block else b""
    grant = Grant(
        1, 1_799_990_000, 1_800_090_000, "netops.example", "change.apply", 1, "east.example"
    )
    blob = issue(private_from_seed(b"\x11" * 32), grant)
    same = len(blob) == 140 and update.endswith(b"\x80\x03\x00\x8c" + blob)
    return same, (
        f"{len(blob)} octets, {'equal to' if same else 'NOT'} the grant inside the vector of 3.27"
    )


def reasons() -> tuple[bool, str]:
    count = passed("tests/unit/test_grant.py::test_each_fault_alone_has_its_own_code")
    return count == 9, f"{count} of 9 codes (7 to 15) reached"


def second_key() -> tuple[bool, str]:
    passed(
        "tests/unit/test_grant.py::"
        "test_a_grant_signed_with_the_second_key_of_the_namespace_is_accepted"
    )
    return True, "a grant signed with the second key of a namespace is accepted"


def strict() -> tuple[bool, str]:
    file = "tests/unit/test_pki.py::"
    passed(
        f"{file}test_strict_on_both_sides_and_tls_1_3_and_each_side_knows_the_other",
        f"{file}test_a_certificate_that_only_strict_checks_refuse_is_refused_on_both_sides",
        f"{file}test_tls_1_2_is_refused",
    )
    return True, "handshake with strict checks on both sides, TLS 1.3"


def certificate_names() -> tuple[bool, str]:
    with tempfile.TemporaryDirectory() as folder:
        ca = create_ca(Path(folder) / "ca")
        found = []
        for name in CERTIFICATES:
            issue_leaf(ca, name, Path(folder) / name)
            leaf = x509.load_pem_x509_certificate((Path(folder) / name / "cert.pem").read_bytes())
            alternative = leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName)
            found.append(alternative.value.get_values_for_type(x509.DNSName))
    ok = found == [[name] for name in CERTIFICATES]
    return (
        ok,
        f"{len(found)} certificates, {'each' if ok else 'NOT each'} with exactly one DNS name",
    )


def hygiene() -> tuple[bool, str]:
    passed("tests/unit/test_hygiene.py")
    return True, "nothing private is tracked"


def ci() -> tuple[bool, str]:
    run = ci_run()
    ok = run["conclusion"] == "success"
    return ok, f"last run on main {'succeeded' if ok else run['conclusion']}"


CHECKS: list[Check] = [
    ("project.lint", lint),
    ("project.tests", tests),
    ("names.grammar", names),
    ("grant.vector", vector),
    ("grant.reasons", reasons),
    ("grant.second_key", second_key),
    ("pki.strict", strict),
    ("pki.names", certificate_names),
    ("hygiene", hygiene),
    ("ci", ci),
]
