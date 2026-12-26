"""The admin API, and the commands that are clients of it (Section 4.12)."""

import asyncio
import socket
import stat
import subprocess
import sys
import time

import pytest
import yaml
from lab import APPLY, DIAG, LOOKUP, Lab
from sessions import EAST, HUB, NOC, WEST, until
from stage import error_of, message, rpc

from abr.core.rib import RoutingCore
from abr.crypto.grant import parse
from abr.dataplane.cards import PATH
from abr.dataplane.errors import Code
from abr.gateway import Gateway
from abr.lab import baselines
from abr.names import Capability

GRANTED = {"namespace": "netops.example", "prefix": "change.apply", "max_extra": 1}


@pytest.fixture
def lab(tmp_path, certificates):
    return Lab(tmp_path, certificates, HUB, EAST, NOC)


@pytest.fixture
async def running(lab):
    async with lab:
        yield lab


async def get(lab, domain, path):
    async with lab.admin(domain) as admin:
        response = await admin.get(path)
        assert response.status_code == 200, response.text
        return response.json()


async def post(lab, at, path, **body):
    async with lab.admin(at) as admin:
        response = await admin.post(path, json=body)
        return response.status_code, response.json()


def ask(client, text="hello", name=APPLY):
    return client.post(f"/cap/{name}", content=rpc("SendMessage", message(text)))


def cells(output):
    """The columns of a table are at least two spaces apart."""
    return [[cell for cell in line.split("  ") if cell.strip()] for line in output.splitlines()]


# What it shows


async def test_summary(running):
    summary = await get(running, NOC, "/summary")
    assert summary["domain"] == NOC
    east, hub = sorted(summary["neighbors"], key=lambda one: one["domain"])
    assert (east["domain"], east["local_role"], east["state"]) == (EAST, "peer", "established")
    assert (hub["domain"], hub["local_role"], hub["state"]) == (HUB, "customer", "established")
    assert (east["accepted"], east["refused"]) == (1, 0)
    assert (hub["accepted"], hub["refused"]) == (3, 0)
    assert 0 < east["seconds"] < 20
    assert east["received"] >= 4  # OPEN, KEEPALIVE, one route and the End-of-RIB
    assert east["sent"] >= 3


async def test_routes(running):
    before = time.time()
    routes = (await get(running, NOC, "/routes"))["routes"]
    assert [(r["capability"], r["via"], r["path"], r["best"]) for r in routes] == [
        (APPLY, EAST, [EAST], True),
        (APPLY, HUB, [EAST, HUB], False),  # the origin first, as in the event log
        (DIAG, HUB, [HUB], True),
        (LOOKUP, HUB, [HUB], True),
    ]
    first, _, diag, _ = routes
    assert (first["preference"], first["safe"], diag["safe"]) == (200, False, True)
    assert (first["blocked"], first["reason"], first["who"]) == (False, None, None)
    assert 0 <= first["age"] < 20
    assert time.time() - before < 5
    [own] = (await get(running, EAST, "/routes"))["routes"][:1]
    assert (own["via"], own["path"], own["preference"]) == (EAST, [], 1000)


async def test_one_route_in_full(running):
    direct, over_hub = (await get(running, NOC, f"/route/{APPLY}"))["routes"]
    assert (direct["via"], direct["directions"]) == (EAST, ["lateral"])
    assert (over_hub["path"], over_hub["directions"]) == ([EAST, HUB], ["up", "down"])
    assert direct["lifetime"] == 60
    grant = direct["grant"]
    assert grant.items() >= (GRANTED | {"origin": EAST, "serial": 1}).items()
    assert grant["not_before"] < time.time() < grant["not_after"]
    assert len(bytes.fromhex(grant["key_id"])) == 8
    assert len(bytes.fromhex(direct["card_digest"])) == 32
    assert list(direct["checks"].values()) == ["passed"] * 20
    assert list(direct["checks"])[0] == "first_hop_mismatch"
    [own, *_] = (await get(running, EAST, f"/route/{APPLY}"))["routes"]
    assert (own["path"], own["checks"]) == ([], {})  # nobody has to check our own agent


async def test_a_refused_route_in_full(running):
    running.change(NOC, neighbors=with_import(running, HUB, ["secops.example/"]))
    await post(running, NOC, "/reload")
    _, refused = (await get(running, NOC, f"/route/{APPLY}"))["routes"]
    assert (refused["via"], refused["reason"], refused["best"]) == (HUB, "policy_denied", False)
    assert refused["who"] is None
    assert list(refused["checks"].values()) == ["passed"] * 5 + ["failed"] + ["not reached"] * 14


async def test_catalog(running):
    async with running.client() as client:
        assert await get(running, NOC, "/catalog") == (await client.get("/catalog")).json()


async def test_the_commands_print_what_the_api_says(running):
    summary = await get(running, NOC, "/summary")
    code, out, _ = await running.abr(NOC, "show", "summary")
    header, *rows = cells(out)
    assert code == 0
    titles = ["Neighbor", "We are", "State", "For", "In", "Out", "Accepted", "Refused"]
    assert [cell.strip() for cell in header] == titles
    assert [[cell.strip() for cell in row][:3] for row in rows] == [
        [one["domain"], one["local_role"], one["state"]] for one in summary["neighbors"]
    ]
    assert [[int(cell) for cell in row[-2:]] for row in rows] == [
        [one["accepted"], one["refused"]] for one in summary["neighbors"]
    ]

    code, out, _ = await running.abr(NOC, "show", "routes")
    assert code == 0
    header, first, second, third, fourth = out.splitlines()
    assert header.split() == "Capability Via Path (nearest first) Pref Safe Age Note".split()
    assert first.startswith(f" *>  {APPLY}  {EAST}  {EAST} ")
    assert second.startswith(f" *   {APPLY}  {HUB}   {HUB} {EAST}  100   no    ")
    assert third.startswith(f" *>  {DIAG}")
    assert "  yes   " in third

    code, out, _ = await running.abr(NOC, "show", "catalog")
    assert (code, [row[0] for row in cells(out)]) == (0, ["Capability", APPLY, DIAG, LOOKUP])


async def test_the_command_for_one_route(running):
    running.change(NOC, neighbors=with_import(running, HUB, ["secops.example/"]))
    await running.abr(NOC, "reload")
    code, out, _ = await running.abr(NOC, "show", "route", APPLY)
    assert code == 0
    good, refused = out.split("\n\n")
    assert good.startswith(f"*> via {EAST}, preference 200, safe no, age ")
    assert "of 60 s\n" in good
    assert "  path:         east.example lateral\n" in good
    assert f"  grant:        {APPLY}\n  extra labels: 1\n  origin:       {EAST}\n" in good
    assert "  checks:       all passed" in good
    assert refused.startswith(f"! via {HUB}")
    assert "  path:         hub.example down, east.example up\n" in refused
    line = "  checks:       1 to 5 passed, 6 policy_denied failed, 7 to 20 not reached"
    assert line in refused
    code, out, _ = await running.abr(EAST, "show", "route", APPLY)
    assert out.startswith(f"*> via {EAST}, preference 1000, safe no, age ")
    assert "  path:         our own agent\n" in out
    assert "  checks:       none, it is our own\n" in out


async def test_a_name_nobody_announces(running):
    for name in "netops.example/nothing", "netops.example/change":  # one is a part of another
        expected = (1, "", f"error: no route for {name}\n")
        assert await running.abr(NOC, "show", "route", name) == expected
    code, _, err = await running.abr(NOC, "show", "route", "nonsense")
    assert (code, err) == (1, "error: not a capability: 'nonsense'\n")


# Drain


async def test_drain_and_undrain(running):
    async with running.client() as client:
        asking = asyncio.create_task(ask(client, "work=0.5"))
        await until(lambda: running.executions(EAST))
        assert await running.abr(EAST, "drain", APPLY) == (0, f"{APPLY}\n", "")
        await until(lambda: running.path(NOC) is None)
        assert "done by agent-east" in (await asking).text  # it was under way
        assert error_of(await ask(client)) == Code.NO_ROUTE
        assert await running.abr(EAST, "undrain") == (0, f"{APPLY}\n", "")
        await until(lambda: running.path(NOC) == [EAST])
        assert "done by agent-east" in (await ask(client)).text
    [drained], [back] = running.events(EAST, "drain"), running.events(EAST, "undrain")
    assert drained["capabilities"] == back["capabilities"] == [APPLY]


async def test_drain_without_a_name_is_for_everything(running):
    assert await post(running, HUB, "/drain") == (200, {"capabilities": [DIAG, LOOKUP]})
    await until(lambda: running.path(NOC, DIAG) is running.path(NOC, LOOKUP) is None)
    assert await post(running, HUB, "/undrain", capability=DIAG) == (200, {"capabilities": [DIAG]})
    await until(lambda: running.path(NOC, DIAG))
    await post(running, HUB, "/reload")  # looks at everything again
    await asyncio.sleep(0.1)
    assert running.path(NOC, LOOKUP) is None
    assert await post(running, NOC, "/drain") == (200, {"capabilities": []})
    assert await running.abr(NOC, "drain") == (0, "nothing\n", "")


async def test_a_drained_agent_stays_drained_when_it_comes_back(running):
    await post(running, EAST, "/drain")
    await running.stop(EAST, "agent")
    await until(lambda: running.events(EAST, "agent_down"))
    running.start(EAST, "agent")
    await until(lambda: len(running.events(EAST, "agent_up")) == 2, limit=10)
    await asyncio.sleep(0.1)
    assert running.path(NOC) is None


async def test_only_our_own_capabilities_can_be_drained(running):
    code, answer = await post(running, NOC, "/drain", capability=APPLY)
    assert (code, answer) == (404, {"error": f"no agent of ours offers {APPLY}"})
    assert await running.abr(NOC, "undrain", APPLY) == (
        1,
        "",
        f"error: no agent of ours offers {APPLY}\n",
    )


# Neighbors


async def test_shut_and_open(running):
    assert await running.abr(NOC, "neighbor", "shut", EAST) == (0, f"{EAST}: idle\n", "")
    await until(lambda: running.path(NOC) == [HUB, EAST])
    [down] = running.events(NOC, "session_down")
    assert "operator" in down["why"]
    summary = await get(running, NOC, "/summary")
    assert {one["domain"]: one["state"] for one in summary["neighbors"]}[EAST] == "idle"
    code, out, _ = await running.abr(NOC, "neighbor", "open", EAST)
    assert (code, out.partition(":")[0]) == (0, EAST)
    await until(lambda: running.path(NOC) == [EAST])


async def test_nobody_we_know(running):
    assert await post(running, NOC, "/neighbor", domain=WEST, action="shut") == (
        404,
        {"error": f"{WEST} is no neighbor"},
    )
    code, _, err = await running.abr(NOC, "neighbor", "open", WEST)
    assert (code, err) == (1, f"error: {WEST} is no neighbor\n")


# Reload


def with_import(lab, domain, entries, **more):
    """The neighbors of noc, with another import list for one of them."""
    neighbors = yaml.safe_load(lab.file(NOC).read_text())["neighbors"]
    return [
        one | ({"import": entries, **more} if one["domain"] == domain else {}) for one in neighbors
    ]


async def test_a_new_list_and_a_new_preference(running):
    running.change(NOC, neighbors=with_import(running, EAST, ["secops.example/"]))
    assert await running.abr(NOC, "reload") == (0, f"changed: {APPLY}\n", "")
    assert running.path(NOC) == [HUB, EAST]
    assert running.events(NOC, "reloaded")[0]["capabilities"] == [APPLY]
    assert await running.abr(NOC, "reload") == (0, "reloaded, the best routes are the same\n", "")
    running.change(NOC, neighbors=with_import(running, EAST, ["*"], prefer=9))
    await post(running, NOC, "/reload")
    assert running.path(NOC) == [EAST]
    assert (await get(running, NOC, "/routes"))["routes"][0]["preference"] == 209
    assert [neighbor.prefer for neighbor in running.gateway(NOC).config.neighbors] == [0, 9]


async def test_a_new_export_list(running):
    running.change(NOC, neighbors=with_import(running, EAST, ["*"]))
    hub = yaml.safe_load(running.file(HUB).read_text())["neighbors"]
    running.change(HUB, neighbors=[one | {"export": ["secops.example/"]} for one in hub])
    await post(running, HUB, "/reload")
    await until(lambda: running.path(NOC, DIAG) is None)
    assert running.path(NOC, LOOKUP) == [HUB]


def without_east(lab, name="other.yaml"):
    """Trust files that do not have the key of east."""
    keys = yaml.safe_load((lab.folder / "domains.yaml").read_text())
    del keys[EAST]
    (lab.folder / name).write_text(yaml.safe_dump(keys))
    return {"domains": str(lab.folder / name), "anchors": str(lab.folder / "anchors.yaml")}


@pytest.mark.parametrize("name", ["domains.yaml", "other.yaml"])
async def test_a_new_trust_file(running, name):
    running.change(NOC, trust=without_east(running, name))
    assert await post(running, NOC, "/reload") == (200, {"capabilities": [APPLY]})
    assert {r["reason"] for r in (await get(running, NOC, f"/route/{APPLY}"))["routes"]} == {
        "no_key"
    }
    code, out, _ = await running.abr(NOC, "show", "routes")
    assert f"  no_key ({EAST})\n" in out


async def test_a_new_grant(running):
    """Grants last a day, so a gateway has to take a new one without a restart."""

    def serial():
        return parse(
            running.gateway(NOC).core.best_exact(Capability.parse(APPLY)).route.grant
        ).serial

    file = running.grant(EAST, APPLY, serial=2)
    await post(running, EAST, "/reload")
    await until(lambda: serial() == 2)

    other = running.grant(EAST, APPLY, serial=3).rename(file.with_name("other.grant"))
    running.change(EAST, agents=[with_offer(running, grant=str(other))])
    await post(running, EAST, "/reload")
    await until(lambda: serial() == 3)


def with_offer(lab, **changes):
    """The agent of east, with other values for its only capability."""
    [agent] = yaml.safe_load(lab.file(EAST).read_text())["agents"]
    return agent | {"capabilities": [agent["capabilities"][0] | changes]}


async def test_a_grant_that_is_none(running):
    (running.folder / EAST / "change.apply.grant").write_bytes(b"garbage")
    await post(running, EAST, "/reload")
    await until(lambda: running.path(NOC) is None)
    [refused] = (await get(running, NOC, f"/route/{APPLY}"))["routes"]
    assert (refused["reason"], refused["grant"]) == ("grant_malformed", None)


async def test_a_new_signing_key(running):
    """Section 3.25: first everybody gets the new public key, then the origin uses it."""
    before = running.gateway(EAST).core.config.private
    new = running.new_key(EAST)  # both keys are in the trust file now
    await post(running, NOC, "/reload")
    await post(running, HUB, "/reload")
    await post(running, EAST, "/reload")
    assert running.gateway(EAST).core.config.private != before
    await until(lambda: running.key_ids(NOC, APPLY)[EAST] == new)
    assert running.path(NOC) == [EAST]


@pytest.mark.parametrize("text", ["domain: [", "domain: east.example", None])
async def test_a_broken_file_changes_nothing(running, text):
    before = await get(running, NOC, f"/route/{APPLY}")
    if text:
        running.file(NOC).write_text(text)
    else:
        running.file(NOC).unlink()
    code, answer = await post(running, NOC, "/reload")
    assert code == 400
    assert str(running.file(NOC)) in answer["error"]
    after = await get(running, NOC, f"/route/{APPLY}")
    assert [r["best"] for r in after["routes"]] == [r["best"] for r in before["routes"]]
    assert running.events(NOC, "reloaded") == []


async def test_a_broken_trust_file_changes_nothing(running):
    running.change(NOC, neighbors=with_import(running, EAST, []))
    (running.folder / "anchors.yaml").write_text("nonsense")
    code, answer = await post(running, NOC, "/reload")
    assert (code, "anchors.yaml" in answer["error"]) == (400, True)
    assert running.path(NOC) == [EAST]  # the new import list is not in use


@pytest.mark.parametrize(
    ("change", "what"),
    [
        ({"hold_time": 9}, "hold_time"),
        ({"lan": {"address": "127.0.0.1"}}, "lan"),
        ({"neighbors": []}, "neighbors"),
        ({"hold_time": 9, "route_lifetime": 30}, "hold_time, route_lifetime"),
    ],
)
async def test_what_needs_a_restart(running, change, what):
    running.change(NOC, **change)
    code, answer = await post(running, NOC, "/reload")
    assert (code, answer) == (400, {"error": f"only a restart can change: {what}"})
    assert running.path(NOC) == [EAST]


async def test_more_that_needs_a_restart(running):
    running.change(NOC, neighbors=with_import(running, EAST, ["*"], max_routes=5))
    assert (await post(running, NOC, "/reload"))[1]["error"].endswith(": neighbors")
    running.change(EAST, agents=[with_offer(running, safe=True)])
    assert (await post(running, EAST, "/reload"))[1]["error"].endswith(": agents")


# Switches for experiments (Section 4.16)


@pytest.fixture
async def switchable(lab, monkeypatch):
    """gw-noc has them, and gw-hub also has the attack tool. gw-east is a normal gateway."""
    monkeypatch.setenv("ABR_LAB", "1")
    lab.change(NOC, lab={})
    lab.change(HUB, lab={"attacker": True})
    async with lab:
        yield lab


async def test_a_new_mode_judges_every_stored_route_again(switchable):
    """And reload is the way back."""
    switchable.change(NOC, trust=without_east(switchable))
    await post(switchable, NOC, "/reload")
    assert switchable.path(NOC) is None
    code, out, _ = await switchable.abr(NOC, "switch", "mode=off")
    assert (code, out.splitlines()[0]) == (0, "mode=off")
    assert switchable.path(NOC) == [EAST]
    assert (await get(switchable, NOC, "/lab"))["mode"] == "off"
    [first, *_] = (await get(switchable, NOC, f"/route/{APPLY}"))["routes"]
    assert first["checks"]["no_key"] == "off"
    assert [event["mode"] for event in switchable.events(NOC, "switched")] == ["off"]
    await post(switchable, NOC, "/reload")
    assert switchable.path(NOC) is None
    assert (await get(switchable, NOC, "/lab"))["mode"] == "path"


async def test_another_import_list_for_one_neighbor(switchable):
    code, _ = await post(switchable, NOC, "/lab", imports={EAST: ["east.example/"]})
    assert (code, switchable.path(NOC)) == (200, [HUB, EAST])
    refused = (await get(switchable, NOC, f"/route/{APPLY}"))["routes"][-1]
    assert (refused["via"], refused["reason"]) == (EAST, "policy_denied")
    await post(switchable, NOC, "/reload")
    assert switchable.path(NOC) == [EAST]


async def test_switches_stay_until_they_change(switchable):
    await post(switchable, NOC, "/lab", mode="origin")
    await post(switchable, NOC, "/lab", leak_check=False)
    _, now = await post(switchable, NOC, "/lab")
    assert (now["mode"], now["leak_check"]) == ("origin", False)
    changed = {"mode": "origin", "leak_check": False}
    assert (await get(switchable, NOC, "/summary"))["lab"] == changed


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ({"mode": "maybe"}, "mode: Input should be 'off', 'origin' or 'path'"),
        ({"mode": "off", "nothing": 1}, "nothing: Extra inputs are not permitted"),
        ({"attack": "H1"}, "this gateway has no attack tool, its file does not say attacker: true"),
        ({"attacker": True, "attack": "H1"}, "only a restart can change: lab"),
        ({"tls_key_log": "keys.txt"}, "only a restart can change: lab"),
        ({"plain_lan": True}, "only a restart can change: lab"),
        ({"imports": {HUB: ["*"], "x.example": ["*"]}}, "lab.imports: x.example is no neighbor"),
        (["mode"], "expected an object with the switches to change"),
    ],
)
async def test_a_wrong_switch_changes_nothing(switchable, change, why):
    before = await get(switchable, NOC, "/lab")
    async with switchable.admin(NOC) as admin:
        response = await admin.post("/lab", json=change)
    assert (response.status_code, response.json()) == (400, {"error": why})
    assert await get(switchable, NOC, "/lab") == before
    assert switchable.events(NOC, "switched") == []


async def test_an_attack_needs_a_gateway_with_the_tool(switchable):
    code, _, err = await switchable.abr(NOC, "attack", "H1")
    why = "this gateway has no attack tool, its file does not say attacker: true"
    assert (code, err) == (1, f"error: {why}\n")
    assert (await switchable.abr(HUB, "attack", "H4"))[0] == 0
    assert (await get(switchable, HUB, "/lab"))["attack"] == "H4"
    assert (await get(switchable, HUB, "/summary"))["lab"] == {"attack": "H4"}
    assert (await switchable.abr(HUB, "attack", "stop"))[0] == 0
    assert (await get(switchable, HUB, "/summary"))["lab"] == {}


async def test_a_normal_gateway_has_no_switches(switchable):
    why = "there is no lab section in the file of this gateway"
    assert await post(switchable, EAST, "/lab", mode="off") == (404, {"error": why})
    for argv in ["switch"], ["switch", "mode=off"], ["attack", "H1"]:
        assert await switchable.abr(EAST, *argv) == (1, "", f"error: {why}\n")


async def test_only_the_lab_loads_the_attack_tool(switchable):
    assert type(switchable.gateway(EAST).core) is RoutingCore
    assert type(switchable.gateway(NOC).core) is baselines.Core
    code = "import sys, abr.cli, abr.gateway; print('abr.lab.attacks' in sys.modules)"
    assert subprocess.check_output([sys.executable, "-c", code], text=True) == "False\n"


async def test_what_hub_does_as_an_attacker(switchable):
    """H7 and H4 between real gateways."""
    await switchable.abr(NOC, "neighbor", "shut", EAST)
    await until(lambda: switchable.path(NOC) == [HUB, EAST])
    async with switchable.client() as client:

        async def card():
            response = await client.get(f"/cap/{APPLY}{PATH}")
            return response.status_code, response.json().get("error")

        assert await card() == (200, None)
        await switchable.abr(HUB, "attack", "H7")
        assert await card() == (502, "CARD_DIGEST_MISMATCH")
        await switchable.abr(HUB, "attack", "H4")
        assert await card() == (200, None)
        assert switchable.events(HUB, "seen") == []  # cards are no requests
        assert (await ask(client)).headers["abrp-served-by"] == EAST
        [seen] = switchable.events(HUB, "seen")
        assert (seen["capability"], seen["who"]) == (APPLY, f"gw.{NOC}")

    def changes(domain):
        changes = switchable.events(domain, "best_changed")
        return [event["path"] for event in changes if event["capability"] == APPLY]

    before = changes(NOC)
    await switchable.stop(EAST, "agent")
    await until(lambda: switchable.path(HUB) is None)
    old = switchable.gateway(NOC).core.best_exact(Capability.parse(APPLY)).route.origin.issued
    switchable.start(EAST, "agent")
    await until(lambda: switchable.path(HUB) == [EAST])
    noc = switchable.gateway(NOC).core
    await until(lambda: noc.best_exact(Capability.parse(APPLY)).route.origin.issued > old)
    assert changes(NOC) == before  # it never heard that the route was gone
    assert changes(HUB)[-2:] == [[], [EAST]]


# The socket, and who may use it


async def test_only_our_own_user_can_open_the_socket(lab):
    place = lab.folder / NOC / "deeper" / "admin.sock"
    lab.change(NOC, admin_socket=str(place))
    lab.start(NOC)
    assert stat.S_IMODE(place.stat().st_mode) == 0o600
    await lab.stop(NOC)
    assert not place.exists()


async def test_the_socket_of_a_gateway_that_was_killed(lab):
    place = lab.folder / NOC / "admin.sock"
    left = socket.socket(socket.AF_UNIX)
    left.bind(str(place))
    left.close()
    lab.start(NOC)
    assert (await get(lab, NOC, "/summary"))["domain"] == NOC
    await lab.stop(NOC)


async def test_the_socket_of_another_gateway(lab):
    """Two files with one admin socket: the second gateway must not take it from the first."""
    lab.change(EAST, admin_socket=str(lab.folder / NOC / "admin.sock"))
    lab.start(NOC)
    await until(lambda: lab.events(NOC, "started"))
    with pytest.raises(OSError, match="another gateway"):
        Gateway(lab.file(EAST))
    assert (await get(lab, NOC, "/summary"))["domain"] == NOC
    await lab.stop(NOC)


def test_a_file_that_is_no_socket_stays(lab):
    place = lab.folder / NOC / "admin.sock"
    place.write_text("important")
    with pytest.raises(OSError, match="in use"):
        Gateway(lab.file(NOC))
    assert place.read_text() == "important"


def test_a_path_that_is_too_long_for_a_socket(lab):
    lab.change(NOC, admin_socket=str(lab.folder / ("x" * 108)))
    with pytest.raises(OSError, match="too long"):
        Gateway(lab.file(NOC))


async def test_nobody_answers(lab):
    code, out, err = await lab.abr(NOC, "show", "summary")
    assert (code, out) == (1, "")
    assert err.startswith(f"error: no gateway answers at {lab.folder / NOC / 'admin.sock'}: ")
    assert err.count("\n") == 1


@pytest.mark.parametrize(
    ("path", "content", "what"),
    [
        ("/drain", b"{", "JSON"),
        ("/drain", b"[]", "object"),
        ("/drain", b'{"capability": "x"}', "capability: not a capability"),
        ("/drain", b'{"name": "x"}', "name: Extra inputs"),
        ("/neighbor", b"", "domain: Field required"),
        ("/neighbor", b'{"domain": "east.example", "action": "kill"}', "action: Input should be"),
    ],
)
async def test_wrong_input(running, path, content, what):
    async with running.admin(NOC) as admin:
        response = await admin.post(path, content=content)
    assert response.status_code == 400
    assert what in response.json()["error"]


async def test_a_get_changes_nothing(running):
    async with running.admin(EAST) as admin:
        for path in ("/drain", "/undrain", "/neighbor", "/reload"):
            assert (await admin.get(path)).status_code == 405
