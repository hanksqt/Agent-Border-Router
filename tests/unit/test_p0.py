"""The decisions of the preflight check that depend on more than one command's output."""

import pytest

from abr.checks.p0 import foreign_users, lua_version, other_labs, outside

SUBNET = "172.20.40.0/24"


def test_our_own_lab_is_not_another_lab():
    assert other_labs(["abr", "abr", ""]) == []
    assert other_labs(["abr", "afb", "afb", "sdwan"]) == ["afb", "sdwan"]


@pytest.mark.parametrize(
    ("networks", "users"),
    [
        ({"bridge": ["172.17.0.0/16"]}, []),
        ({"abr-mgmt": ["172.20.40.0/24"]}, []),  # our own lab is up
        ({"other": ["172.20.0.0/16"]}, ["other"]),
        ({"b": ["172.20.40.128/25"], "a": ["172.20.40.0/24"]}, ["a", "b"]),
        ({"v6": ["fd00::/64"], "none": []}, []),
    ],
)
def test_the_lab_subnet_is_taken_only_by_foreign_networks(networks, users):
    assert foreign_users(networks, SUBNET) == users


@pytest.mark.parametrize(
    ("text", "ok"), [("32768\t60999\n", True), ("1024 65535", False), ("61179 61200", False)]
)
def test_the_session_port_must_lie_outside_the_range_for_outgoing_ports(text, ok):
    assert outside(text, 61179) is ok


@pytest.mark.parametrize(
    ("text", "version"),
    [
        ("  +Lua 5.4.8                   +Zstandard 1.5.7", "5.4.8"),
        ("with libpcap, with Lua 5.4.6, with GnuTLS 3.8.3", "5.4.6"),
        (" Without:\n  -Lua", ""),
        ("with libpcap, without Lua, with GnuTLS 3.8.3", ""),
    ],
)
def test_lua_support_is_read_from_both_styles_of_tshark_version_text(text, version):
    assert lua_version(text) == version
