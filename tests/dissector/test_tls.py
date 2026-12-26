"""A real session inside TLS. The secrets that decrypt it are in the capture file itself."""

from abr import ROOT
from abr.checks.common import tshark

GOLDEN = ROOT / "tests/golden/abrp-tls.pcapng"
EAST, HUB = "127.20.0.2", "127.40.0.2"


def rows(only, *names):
    chosen = [option for name in names for option in ("-e", name)]
    return [
        line.split("\t")
        for line in tshark(GOLDEN, "-Y", only, "-T", "fields", *chosen).splitlines()
    ]


def test_the_whole_story_of_the_session_can_be_read_without_any_option():
    messages = rows("abrp", "ip.src", "_ws.col.info")
    assert [info for source, info in messages if source == EAST] == [
        "OPEN east.example, customer, hold time 3 s",
        "KEEPALIVE",
        "UPDATE netops.example/change.apply path [east.example]",
        "UPDATE End-of-RIB",
        "UPDATE withdraw netops.example/change.apply",
    ]
    assert [info for source, info in messages if source == HUB] == [
        "OPEN hub.example, provider, hold time 3 s",
        "KEEPALIVE",
        "UPDATE End-of-RIB",
        "KEEPALIVE",
        "KEEPALIVE",
        "NOTIFICATION 4/0 hold timer expired",
    ]


def test_the_hold_timer_ran_out_three_seconds_after_the_last_word_and_reset_the_connection():
    last_word = max(float(at) for (at,) in rows(f"abrp && ip.src == {EAST}", "frame.time_relative"))
    ((expired,),) = rows("abrp.type == 3", "frame.time_relative")
    assert 2.9 <= float(expired) - last_word <= 3.5
    assert rows("tcp.flags.reset == 1 || tcp.flags.fin == 1", "ip.src")[0] == [HUB]


def test_nothing_is_malformed():
    assert rows("abrp.malformed || _ws.malformed || _ws.lua.error", "frame.number") == []
