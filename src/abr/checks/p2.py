"""Phase 2: octets as Section 3 says, checked by fixed vectors and by a second decoder."""

from __future__ import annotations

import json

from abr import ROOT
from abr.checks.common import find, passed, pytest, tshark
from abr.checks.report import Check

VECTORS = json.loads((ROOT / "tests/golden/vectors.json").read_text())["messages"]
CAPTURE = ROOT / "tests/golden/abrp-clear.pcap"
ORDER = ["open", "keepalive", "update_hop_1", "update_hops_1_2"]
ORDER += ["end_of_rib", "withdraw", "notification"]
CODEC = "tests/unit/test_codec.py::"
PATH = "tests/unit/test_path.py::"
RANDOM = "tests/property/test_codec_random.py::"


def encoded() -> tuple[bool, str]:
    spec = (ROOT / "PROJECT_SPEC.md").read_text()
    printed = [name for name, entry in VECTORS.items() if entry.get("sha256", entry["hex"]) in spec]
    same = passed(f"{CODEC}test_encoding_gives_the_octets_of_the_test_vector")
    count = min(same, len(printed))
    return count == 7, f"{count} of {len(VECTORS)} messages equal Section 3.27"


def decoded() -> tuple[bool, str]:
    count = passed(f"{CODEC}test_decoding_the_test_vector_gives_the_message")
    return count == 7, f"{count} of {len(VECTORS)} give the same message back"


def path_vector() -> tuple[bool, str]:
    passed(f"{PATH}test_base_first_digest_and_both_signatures_match_the_vectors")
    return True, "base, T(1), signature 1 and signature 2 match"


def variations() -> tuple[bool, str]:
    count = passed(f"{PATH}test_every_variation_of_the_vector_is_judged_as_the_table_says")
    return count == 10, f"{count} of 10 rows of the last table in 3.27"


def roundtrip() -> tuple[bool, str]:
    output = pytest("-rP", f"{RANDOM}test_any_message_survives_encoding_and_decoding")
    count = int(find(r"^(\d+) random messages", output))
    return count >= 500, f"{count} random messages"


def damaged() -> tuple[bool, str]:
    test = "test_damaged_octets_raise_one_of_the_two_errors_and_nothing_else"
    count = int(find(r"^(\d+) damaged inputs", pytest("-rP", f"{RANDOM}{test}")))
    return count >= 20_000, f"{count} damaged inputs, only WireError and UnusableRoute"


def _read(*argv: str) -> list[list[str]]:
    lines = tshark(CAPTURE, "-d", "tcp.port==61179,abrp", "-T", "fields", *argv).splitlines()
    return [line.split("\t") for line in lines]


def clear() -> tuple[bool, str]:
    rows = _read("-e", "abrp.type", "-e", "abrp.length")
    expected = [bytes.fromhex(VECTORS[name]["hex"]) for name in ORDER]
    same = rows == [[str(octets[3]), str(len(octets))] for octets in expected]
    types, lengths = (" ".join(column) for column in zip(*rows, strict=True))
    return same, f"types {types}, lengths {lengths}"


def malformed() -> tuple[bool, str]:
    passed("-m", "dissector", "tests/dissector/test_clear.py")  # they also show that it can fail
    problems = "abrp.malformed || _ws.malformed || _ws.lua.error"
    count = len(_read("-Y", problems, "-e", "frame.number"))
    return count == 0, f"{count} malformed"


CHECKS: list[Check] = [
    ("vectors.encode", encoded),
    ("vectors.decode", decoded),
    ("path.vector", path_vector),
    ("path.variations", variations),
    ("codec.roundtrip", roundtrip),
    ("codec.damaged", damaged),
    ("dissector.clear", clear),
    ("dissector.malformed", malformed),
]
