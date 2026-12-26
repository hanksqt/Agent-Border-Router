"""The event log of Section 4.13."""

import errno
import io
import json

from abr.events import EventLog


def test_every_event_is_one_json_object_per_line_with_time_name_and_domain():
    stream = io.StringIO()
    log = EventLog("east.example", stream, clock=lambda: 1_800_000_000.123456)
    log.write("session_up", neighbor="hub.example", hold=3, ms=12)
    log.write("session_down", neighbor="hub.example", why="line\nbreak \u00e9")
    first, second = stream.getvalue().splitlines()
    assert json.loads(first) == {
        "t": 1_800_000_000.1235,
        "ev": "session_up",
        "domain": "east.example",
        "neighbor": "hub.example",
        "hold": 3,
        "ms": 12,
    }
    assert json.loads(second)["why"] == "line\nbreak \u00e9"


def test_an_event_is_in_the_file_as_soon_as_it_is_written(tmp_path):
    with (tmp_path / "events.jsonl").open("w") as stream:
        EventLog("east.example", stream).write("started")
        assert json.loads((tmp_path / "events.jsonl").read_text())["ev"] == "started"


def test_a_full_disk_does_not_stop_anything(caplog):
    class Full(io.StringIO):
        def flush(self):
            raise OSError(errno.ENOSPC, "No space left on device")

    EventLog("east.example", Full()).write("session_up")
    assert "the event session_up is lost: [Errno 28] No space left on device" in caplog.text


def test_values_that_json_does_not_know_are_written_as_text():
    stream = io.StringIO()
    EventLog("east.example", stream).write("dial_failed", error=OSError("no route"))
    assert json.loads(stream.getvalue())["error"] == "no route"
