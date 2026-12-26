"""What Phase 12 makes of the report of the A2A conformance kit."""

import pytest

from abr.checks import p12

REPORT = """<?xml version="1.0" encoding="utf-8"?>
<testsuites name="pytest tests">
<testsuite name="pytest" errors="1" failures="1" skipped="2" tests="5" time="33.1">
<testcase classname="tests.a.TestCard" name="test_present" time="0.004" />
<testcase classname="tests.a.TestCard" name="test_must[X-1-jsonrpc]" time="0.1">
<failure message="AssertionError: X-1">tests/a.py:9: in test_must</failure></testcase>
<testcase classname="tests.b" name="test_setup" time="0.0">
<error message="failed on setup">no</error></testcase>
<testcase classname="tests.b" name="test_grpc" time="0.0">
<skipped type="pytest.skip" message="Transport 'grpc' not configured">b.py:3</skipped></testcase>
<testcase classname="tests.b" name="test_should" time="0.0">
<properties><property name="level" value="should" /></properties>
<skipped type="pytest.xfail" message="" /></testcase>
</testsuite></testsuites>
"""


def test_the_outcome_of_every_test(tmp_path):
    file = tmp_path / "report.xml"
    file.write_text(REPORT)
    assert p12.outcomes(file) == {
        "tests.a.TestCard.test_present": "passed",
        "tests.a.TestCard.test_must[X-1-jsonrpc]": "failure",
        "tests.b.test_setup": "error",
        "tests.b.test_grpc": "skipped",
        "tests.b.test_should": "skipped",
    }


@pytest.mark.parametrize("there", [{"a": "failure"}, {"a": "error"}, {"a": "skipped"}, {}])
def test_what_passes_only_without_abrp_is_found(there):
    direct = {"a": "passed", "b": "passed", "c": "failure", "d": "skipped"}
    through = {"b": "passed", "c": "failure", "d": "skipped"}
    assert p12.lost(direct, through | there) == ["a"]
    assert p12.lost(direct, through | {"a": "passed", "c": "passed"}) == []


KNOWN = dict.fromkeys(p12.CACHING | p12.MEDIA, "failure") | {"good": "passed", "other": "skipped"}
BEHIND = KNOWN | dict.fromkeys(p12.CACHING, "passed")


@pytest.mark.parametrize(
    ("change", "good"),
    [
        ({}, True),
        ({"good": "failure"}, False),
        ({"good": "error"}, False),
        (dict.fromkeys(p12.MEDIA, "passed"), False),  # then the text about it is wrong
    ],
)
def test_the_kit_fails_where_we_say_and_nowhere_else(monkeypatch, change, good):
    monkeypatch.setattr(p12, "direct", lambda: KNOWN | change)
    monkeypatch.setattr(p12, "through", lambda: ("hub east", BEHIND | change))
    assert (p12.alone()[0], p12.behind()[0]) == (good, good)


def test_the_kit_has_to_go_through_three_domains(monkeypatch):
    monkeypatch.setattr(p12, "through", lambda: ("east", BEHIND))
    assert p12.behind() == (False, "path east, 3 passed, 1 failed, 1 skipped")


def test_what_gets_lost_on_the_way_is_named(monkeypatch):
    monkeypatch.setattr(p12, "direct", lambda: KNOWN)
    monkeypatch.setattr(p12, "through", lambda: ("hub east", BEHIND))
    text = "fails through ABRP that passes directly"
    assert p12.compared() == (True, f"no test {text}")
    monkeypatch.setattr(p12, "through", lambda: ("hub east", BEHIND | {"good": "failure"}))
    assert p12.compared() == (False, f"good {text}")
