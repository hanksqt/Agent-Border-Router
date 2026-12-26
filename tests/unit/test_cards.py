"""Agent cards (Section 3.22)."""

import json
from dataclasses import replace
from hashlib import sha256

import pytest
from hops import http, says
from network import EAST, HUB, KEYS, NOC, WEST, granted
from stage import APPLY, CARD, LOOKUP, Stage

from abr.dataplane import forward
from abr.dataplane.cards import client_card
from abr.names import Capability

FASTER = Capability.parse("netops.example/change.apply.srlinux")
WELL_KNOWN = "/.well-known/agent-card.json"
FULL = {
    "name": "agent-east",
    "description": "Applies changes. \u00e9",
    "version": "1.0.0",
    "supportedInterfaces": [
        {"url": "https://10.20.0.10:9443/", "protocolBinding": "JSONRPC", "protocolVersion": "1.0"},
        {"url": "https://10.20.0.10:9443/v1", "protocolBinding": "HTTP+JSON"},
    ],
    "capabilities": {"streaming": True, "pushNotifications": True, "extendedAgentCard": True},
    "defaultInputModes": ["text/plain"],
    "skills": [{"id": "s", "name": "n", "tags": ["x"]}],
    "signatures": [{"protected": "x", "signature": "y"}],
}


def edited(card, name=APPLY):
    return json.loads(client_card(json.dumps(card).encode(), name, "https://gw.noc.example:8443"))


def test_the_client_only_ever_sees_our_url():
    assert edited(FULL, FASTER) == {
        "name": "agent-east",
        "description": "Applies changes. \u00e9",
        "version": "1.0.0",
        "supportedInterfaces": [
            {
                "url": "https://gw.noc.example:8443/cap/netops.example/change.apply.srlinux",
                "protocolBinding": "JSONRPC",
                "protocolVersion": "1.0",
            }
        ],
        "capabilities": {
            "streaming": True,
            "pushNotifications": False,
            "extendedAgentCard": False,
        },
        "defaultInputModes": ["text/plain"],
        "skills": [{"id": "s", "name": "n", "tags": ["x"]}],
    }


def test_older_fields_with_the_address_of_the_agent_are_gone_too():
    """A2A 0.3 had the URL at the top, and SDKs still read it."""
    old = {
        "url": "https://10.20.0.10:9443/",
        "preferredTransport": "JSONRPC",
        "additionalInterfaces": [{"url": "https://10.20.0.10:9443/v1", "transport": "GRPC"}],
        "protocolVersion": "0.3.0",
        "supported_interfaces": [{"url": "https://10.20.0.10:9443/"}],
        "Signatures": [1],
    }
    assert edited(old | {"name": "x"}) == edited({"name": "x"})


@pytest.mark.parametrize("can", [None, [], "all", {"push_notifications": True, "a": 1}])
def test_odd_capabilities(can):
    changed = edited({"capabilities": can})["capabilities"]
    assert changed.pop("pushNotifications") is changed.pop("extendedAgentCard") is False
    assert changed == ({"a": 1} if isinstance(can, dict) else {})


@pytest.mark.parametrize("raw", [b"", b"[]", b"{", b"\xff\xff", b"[" * 100_000])
def test_what_is_no_card(raw):
    with pytest.raises(ValueError):
        client_card(raw, APPLY, "https://x")


# Through the gateways


@pytest.fixture
async def stage(certificates, tmp_path, monkeypatch):
    monkeypatch.setattr(forward, "CARD_WAITS", (0.001, 0.001, 0.001))
    stage = Stage(certificates, tmp_path)
    yield stage
    await stage.transport.aclose()


def announce(stage, domain, card, name=APPLY):
    """The agent of a domain has this card now."""
    stage.net[domain].local_up(name, granted(name, domain), False, sha256(card).digest())
    stage.net.settle()


async def card(stage, name=APPLY, who="noc-ops.noc.example", **headers):
    return await stage.get("lan", f"/cap/{name}{WELL_KNOWN}", who, **headers)


async def test_the_first_gateway_checks_and_edits(stage):
    raw = json.dumps(FULL).encode()
    announce(stage, EAST, raw)
    async with stage.hop(EAST, says(http(raw))) as east:
        response = await card(stage, FASTER, host="evil.example")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    assert response.headers["cache-control"] == "max-age=5"
    [interface] = response.json()["supportedInterfaces"]
    assert interface["url"] == f"https://gw.noc.example:8443/cap/{FASTER}"
    [asked] = east.asked
    assert (asked.method, asked.path) == ("GET", f"/fwd/{APPLY}{WELL_KNOWN}")
    assert asked.headers["abrp-origin"] == EAST


async def test_a_client_that_has_it_already(stage):
    announce(stage, EAST, CARD)
    async with stage.hop(EAST, says(http(CARD))):
        first = await card(stage)
        again = await card(stage, if_none_match=first.headers["etag"])
        other = await card(stage, FASTER, if_none_match=first.headers["etag"])
    assert (again.status_code, again.content) == (304, b"")
    assert again.headers["etag"] == first.headers["etag"]
    assert other.status_code == 200


async def test_the_agent_has_just_changed_its_card(stage):
    announce(stage, EAST, CARD)
    async with stage.hop(EAST, says(http(b"{}"), http(b"{}"), http(b"{}"), http(CARD))) as east:
        assert (await card(stage)).status_code == 200
    assert len(east.asked) == 4


async def test_a_card_that_was_changed_on_the_way(stage):
    announce(stage, EAST, CARD)
    async with stage.hop(EAST, says(http(CARD + b" "))) as east:
        response = await card(stage)
    assert response.status_code == 502
    assert response.json() == {"error": "CARD_DIGEST_MISMATCH", "gateway": NOC}
    assert len(east.asked) == 4
    assert stage.log.of("request_failed")[0]["reason"] == "CARD_DIGEST_MISMATCH"


async def test_a_signed_card_that_is_none(stage):
    announce(stage, EAST, b"[]")
    async with stage.hop(EAST, says(http(b"[]"))):
        assert (await card(stage)).status_code == 502


async def test_the_next_best_way_to_the_card(stage):
    """gw-east does not take the connection."""
    announce(stage, EAST, CARD)
    async with stage.hop(HUB, says(http(CARD))) as hub:
        assert (await card(stage)).status_code == 200
    assert hub.asked[0].headers["abrp-origin"] == EAST


@pytest.mark.parametrize("status", [500, 502, 508, 302])
async def test_a_next_gateway_that_has_no_card(stage, status):
    async with stage.hop(EAST, says(http(b"", status, location="https://evil.example/"))):
        response = await card(stage)
    assert (response.status_code, response.json()["error"]) == (502, "NEXT_HOP_UNREACHABLE")


async def test_other_errors_are_errors_of_http(stage):
    async def hangs_up(asked, writer):
        writer.close()

    nothing = Capability.parse("netops.example/nothing")
    assert (await card(stage, nothing)).status_code == 404
    assert (await card(stage, "x")).status_code == 404
    assert (await card(stage, who="gw.east.example")).status_code == 403
    assert (await card(stage, abrp_start_by="soon")).status_code == 400
    assert (await card(stage)).status_code == 502  # everybody refuses the connection
    stage.clock.advance(5)  # nobody is blocked any more
    stage.core.tick()
    async with stage.hop(EAST, hangs_up), stage.hop(HUB, hangs_up):
        response = await card(stage)
    assert (response.status_code, response.json()["error"]) == (502, "NEXT_HOP_UNREACHABLE")
    async with stage.hop(EAST, says(http(b"", 404))):
        assert (await card(stage)).status_code == 404


async def test_the_card_of_our_own_agent(certificates, tmp_path):
    stage = Stage(certificates, tmp_path, HUB)
    stage.agent(LOOKUP, safe=True)
    response = await card(stage, LOOKUP, "someone.hub.example")
    [interface] = response.json()["supportedInterfaces"]
    assert interface["url"] == f"https://gw.hub.example:8443/cap/{LOOKUP}"


async def test_what_the_last_gateway_says_to_its_neighbors(certificates, tmp_path):
    stage = Stage(certificates, tmp_path, EAST)
    agent = stage.agent()
    agent.card = json.dumps(FULL).encode()
    headers = {"abrp_via": NOC, "abrp_requested": str(APPLY), "abrp_origin": EAST}

    async def ask(peer=f"gw.{NOC}", **changed):
        path = f"/fwd/{APPLY}{WELL_KNOWN}"
        return await stage.get("wan", path, peer, **headers | changed)

    assert (await ask()).content == agent.card
    assert (await ask("gw.stranger.example")).status_code == 403
    assert (await ask(abrp_via=f"{EAST}, {NOC}")).status_code == 508
    assert (await ask(abrp_origin="x")).status_code == 400
    assert (await ask(abrp_origin=WEST)).status_code == 404
    config = stage.core.config
    closed = replace(config.neighbors[NOC], exports=())
    stage.core.reconfigure(replace(config, neighbors={**config.neighbors, NOC: closed}), KEYS)
    assert (await ask()).status_code == 404
    await stage.transport.aclose()
