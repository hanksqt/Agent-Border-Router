"""12 containers, 11 links, and who can reach whom (Sections 4.3, 4.4 and 4.6)."""

import json
import os
import signal
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
import yaml
from typer.testing import CliRunner

from abr import ROOT, LabNotReady
from abr.cli import app

NOC, EAST, WEST, HUB = "noc.example", "east.example", "west.example", "hub.example"
APPLY = "netops.example/change.apply"
ROUTES = {  # the table in Section 4.5
    APPLY: [EAST],
    "netops.example/diag.path": [HUB],
    "secops.example/ioc.lookup": [HUB],
    "secops.example/host.isolate": [HUB, WEST],
}
GATEWAYS = ["gw-noc", "gw-east", "gw-west", "gw-hub", "gw-rogue"]
AGENTS = ["agent-east", "agent-west", "agent-hub", "agent-rogue"]
NODES = ["inet", "dns", "noc-ops", *GATEWAYS, *AGENTS]


def everywhere(inside, *argv):
    """The output of a command in every node."""
    with ThreadPoolExecutor(4) as pool:
        done = dict(zip(NODES, pool.map(lambda node: inside(node, *argv), NODES), strict=True))
    assert {code for code, _ in done.values()} == {0}, done
    return {node: output for node, (_, output) in done.items()}


def test_all_nodes_and_links(lab, inside):
    """Both ends of every link know each other's number, and are up."""
    assert sorted(lab.look().values()) == sorted(NODES)
    ports = {
        (node, one["ifname"]): one
        for node, output in everywhere(inside, "ip", "-json", "link").items()
        for one in json.loads(output)
    }
    links = yaml.safe_load((ROOT / "lab/abr.clab.yml").read_text())["topology"]["links"]
    assert len(links) == 11
    for link in links:
        one, other = (ports[tuple(end.split(":"))] for end in link["endpoints"])
        assert one["link_index"] == other["ifindex"], link
        assert other["link_index"] == one["ifindex"], link
        assert (one["operstate"], other["operstate"]) == ("UP", "UP")
    assert len([port for _, port in ports if port != "lo"]) == 2 * 11 + 1  # and one to Docker


def test_only_inet_forwards(inside):
    values = everywhere(inside, "cat", "/proc/sys/net/ipv4/ip_forward")
    assert {node for node, value in values.items() if value != "0\n"} == {"inet"}
    assert values["inet"] == "1\n"


REACH = """
import socket, sys
for host, port in zip(sys.argv[1::2], sys.argv[2::2]):
    try:
        socket.create_connection((host, int(port)), 1).close()
        print("yes")
    except OSError:
        print("no")
"""


def reach(inside, node, *places):
    """Which of these places answer on TCP, seen from a node."""
    code, output = inside(node, "python", "-c", REACH, *" ".join(places).replace(":", " ").split())
    assert code == 0, output
    return dict(zip(places, output.split(), strict=True))


def test_a_client_reaches_nothing_but_its_own_gateway(healthy, inside):
    """Neither another gateway nor an agent, although a way out through Docker is there."""
    assert reach(
        inside,
        "noc-ops",
        *("gw.noc.example:8443", "203.0.113.2:8443", "203.0.113.6:8443", "10.20.0.10:9443"),
    ) == {
        "gw.noc.example:8443": "yes",
        "203.0.113.2:8443": "no",
        "203.0.113.6:8443": "no",
        "10.20.0.10:9443": "no",
    }


def test_an_agent_reaches_nothing_but_its_own_gateway(healthy, inside):
    """Its default route points to the gateway, and that one does not forward."""
    places = ["10.20.0.1:8443", "203.0.113.2:8443", "203.0.113.14:8443", "10.30.0.10:9443"]
    assert list(reach(inside, "agent-east", *places).values()) == ["yes", "no", "no", "no"]


def test_only_the_client_has_a_way_out(inside):
    """The Docker network is there for the Claude API."""
    routes = everywhere(inside, "ip", "-json", "route")
    outside = {
        node
        for node, output in routes.items()
        if any(one["dev"] == "eth0" for one in json.loads(output))
    }
    assert outside == {"noc-ops"}


def test_the_image_has_the_locked_versions(inside):
    """After a change of a version somebody has to run make image."""
    code, output = inside("gw-noc", "cat", "/opt/abr/uv.lock")
    assert (code, output) == (0, (ROOT / "uv.lock").read_text())


def test_nobody_can_write_to_the_repo(inside):
    for path in ("/opt/abr/src/abr/x", "/etc/abr/x"):
        code, output = inside("gw-noc", "touch", path)
        assert (code, "Read-only file system" in output) == (1, True)
    for path in ("/run/secrets/x", "/opt/abr/lab/x"):
        assert "Read-only" in inside("noc-ops", "touch", path)[1]


# Roles


def best_at_noc(lab):
    routes = lab.admin(NOC, "GET", "/routes")["routes"]
    return {one["capability"]: one["path"][::-1] for one in routes if one["best"]}


def test_up_from_nothing(lab):
    lab.stop()
    assert lab.processes() == {}
    assert len(lab.look()) == 12
    assert set(lab.states().values()) == {"stopped"}
    assert len(lab.missing()) == 10
    seconds = lab.up()
    assert 0 < seconds < 20
    print(f"healthy after {seconds:.1f} s")
    assert lab.missing() == []
    assert set(lab.states()) == {"dns", *GATEWAYS, *AGENTS}
    assert set(lab.states().values()) == {"running"}
    assert best_at_noc(lab) == ROUTES


def test_a_ticket_from_the_container_of_the_client(healthy):
    ticket = yaml.safe_load((ROOT / "tests/data/tickets.yaml").read_text())[12]["ticket"]
    done = subprocess.run(healthy.noc("ticket", ticket), capture_output=True, text=True)
    assert (done.returncode, done.stderr) == (0, "")
    assert done.stdout.startswith("choice:       secops.example/ioc.lookup\n")
    assert done.stdout.endswith("answer:       done by agent-hub\n")


def test_up_twice(healthy):
    before = healthy.processes().keys()
    assert len(before) == 10
    healthy.up()
    assert healthy.processes().keys() == before


@pytest.mark.parametrize(
    ("fault", "role", "state"),
    [
        ("F1", "agent-east", "stopped"),
        ("F2", "agent-east", "frozen"),
        ("F3", "gw-east", "stopped"),
        ("F4", "gw-east", "frozen"),
        ("F7", "agent-hub", "stopped"),
    ],
)
def test_a_role_that_is_killed_or_frozen(healthy, fault, role, state):
    """Only that one, and never its container."""
    containers, before = healthy.look(), time.time()
    t0 = healthy.fault(fault)
    assert before <= t0 < before + 0.1
    others = {one for one, now in healthy.states().items() if now != "running"}
    assert (healthy.states()[role], others) == (state, {role})
    assert healthy.missing() == [f"{role} is {state}"]
    healthy.heal()
    assert healthy.missing() == []
    assert healthy.look() == containers


def test_a_signal_to_a_role_that_does_not_run(healthy):
    healthy.fault("F1")
    with pytest.raises(LabNotReady, match="agent-east is stopped"):
        healthy.fault("F1")


def test_drain_and_then_stop(healthy):
    healthy.fault("F6")
    assert healthy.states()["agent-east"] == "stopped"
    assert best_at_noc(healthy)[APPLY] == [HUB, WEST]


def test_what_a_gateway_refuses(healthy):
    """The same errors as in the local lab."""
    with pytest.raises(ValueError, match="moon.example is no neighbor"):
        healthy.admin(NOC, "POST", "/neighbor", domain="moon.example", action="shut")
    healthy.signal("gw-rogue", signal.SIGKILL)
    with pytest.raises(OSError, match="no gateway answers at /run/abr/admin.sock"):
        healthy.admin("rogue.example", "GET", "/summary")


def test_a_role_that_cannot_start(lab, inside):
    """Somebody else has its port. The error names the role and says why it gave up."""

    def complaints():
        return inside("agent-east", "cat", "/var/log/abr/out.log")[1].count("ddress already in use")

    before = complaints()
    lab.stop()
    occupy = "import socket, time; s = socket.create_server(('10.20.0.10', 9443)); time.sleep(60)"
    with subprocess.Popen(["docker", "exec", "clab-abr-agent-east", "python", "-c", occupy]):
        time.sleep(0.5)
        with pytest.raises(LabNotReady, match=r"agent-east is stopped: .*[Aa]ddress already in"):
            lab.up()
        assert inside("agent-east", "pkill", "--full", "create_server") == (0, "")
    assert complaints() > before
    lab.up()
    assert lab.missing() == []


def test_a_request_and_its_records(healthy, tmp_path):
    start = time.time()
    command = healthy.noc("send", APPLY, "add a VLAN")
    done = subprocess.run(command, capture_output=True, text=True, timeout=20)
    assert (done.returncode, done.stderr) == (0, "")
    assert "done by agent-east" in done.stdout
    healthy.collect(tmp_path, start)
    [executed] = map(json.loads, (tmp_path / "executions.jsonl").read_text().splitlines())
    assert (executed["agent"], executed["capability"]) == ("agent-east", APPLY)
    healthy.collect(tmp_path, 0)
    events = [json.loads(line) for line in (tmp_path / "events.jsonl").read_text().splitlines()]
    assert {one["domain"] for one in events} == set(healthy.lab.domains)
    owner = {(tmp_path / name).stat().st_uid for name in ("events.jsonl", "executions.jsonl")}
    assert owner == {os.getuid()}


def test_the_commands(healthy):
    def abr(*argv):
        done = CliRunner().invoke(app, ["lab", *argv, "--backend", "clab"])
        return done.exit_code, done.stdout, done.stderr

    code, out, _ = abr("status")
    assert (code, out.count("running"), out.splitlines()[-1]) == (0, 10, "healthy")
    assert abr("fault", "F1")[0] == 0
    code, out, _ = abr("status")
    assert (code, out.count("running"), out.count("stopped")) == (2, 9, 1)
    code, out, _ = abr("heal")
    assert (code, out.partition(" after ")[0]) == (0, "healthy")
    done = CliRunner().invoke(app, ["lab", "gen"])
    why = "the lab is running, stop it first: abr lab down --backend clab"
    assert (done.exit_code, done.stderr) == (1, f"error: {why}\n")
