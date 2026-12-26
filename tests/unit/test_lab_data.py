"""lab/lab.yaml, the topology next to it, and what the generator makes of them (4.4 to 4.10)."""

import copy
import re
import shutil
import stat
import time
from datetime import UTC, datetime, timedelta
from ipaddress import ip_interface
from pathlib import Path

import dns.zone
import pytest
import yaml
from cryptography import x509
from cryptography.x509.oid import NameOID
from typer.testing import CliRunner

from abr import ROOT
from abr.cli import app
from abr.config import AgentConfig, ClientConfig, GatewayConfig, load
from abr.core.reasons import Reason
from abr.crypto import grant
from abr.crypto.keys import KeyStore, key_id, load_private, public_bytes
from abr.lab import gen
from abr.lab.gen import FILE, LabData, check, generate
from abr.names import Capability

NOC, EAST, WEST = "noc.example", "east.example", "west.example"
HUB, ROGUE = "hub.example", "rogue.example"
SHORT = {NOC: "noc", EAST: "east", WEST: "west", HUB: "hub", ROGUE: "rogue"}
APPLY, FALSE = "netops.example/change.apply", "netops.example/change.apply.srlinux"
DIAG = "netops.example/diag.path"
LOOKUP, ISOLATE = "secops.example/ioc.lookup", "secops.example/host.isolate"
OFFERS = {EAST: {APPLY}, WEST: {APPLY, DIAG, ISOLATE}, HUB: {DIAG, LOOKUP}, ROGUE: {FALSE}}


@pytest.fixture(scope="module")
def lab():
    return load(FILE, LabData)


@pytest.fixture(scope="module")
def topology():
    return yaml.safe_load((ROOT / "lab/abr.clab.yml").read_text())["topology"]


@pytest.fixture(scope="module")
def made(tmp_path_factory):
    run = tmp_path_factory.mktemp("made") / "run"
    generate(FILE, run)
    return run


# The two files


def addresses(topology):
    """Which address has which interface, and the default route of each node."""
    found, routes = {}, {}
    for name, node in topology["nodes"].items():
        for command in node["exec"]:
            if match := re.fullmatch(r"ip addr add (\S+) dev (eth\d)", command):
                assert (name, match[2]) not in found
                found[name, match[2]] = ip_interface(match[1])
            elif match := re.fullmatch(r"ip route add default via (\S+)", command):
                routes[name] = match[1]
    return found, routes


def test_lab_yaml_and_the_topology_agree(lab, topology):
    """12 nodes, 11 links and 22 addresses."""
    found, routes = addresses(topology)
    expected = {("dns", "eth1"): f"{lab.dns.address}/30"}
    links, ways = {("inet:eth6", "dns:eth1")}, {}
    for number, domain in enumerate(lab.domains.values(), 1):
        gateway = f"gw-{domain.short}"
        expected[gateway, "eth1"] = f"{domain.wan}/30"
        expected[gateway, "eth2"] = f"{domain.lan}/24"
        expected[domain.host, "eth1"] = f"{domain.host_ip}/24"
        links |= {
            (f"inet:eth{number}", f"{gateway}:eth1"),
            (f"{gateway}:eth2", f"{domain.host}:eth1"),
        }
        if domain.host.startswith("agent-"):
            ways[domain.host] = str(domain.lan)
    for one, other in links:  # the router has the other usable address of each /30
        if one.startswith("inet:"):
            there = ip_interface(expected[tuple(other.split(":"))])
            [router] = [ip for ip in there.network.hosts() if ip != there.ip]
            expected["inet", one.partition(":")[2]] = f"{router}/30"
            ways[other.partition(":")[0]] = str(router)
    assert {place: str(address) for place, address in found.items()} == expected
    assert routes == ways
    assert {tuple(link["endpoints"]) for link in topology["links"]} == links
    assert set(topology["nodes"]) == {name for name, _ in expected}
    assert (len(topology["nodes"]), len(topology["links"]), len(found)) == (12, 11, 22)
    assert f"echo {lab.domains[NOC].lan} gw.{NOC} >>" in topology["nodes"]["noc-ops"]["exec"][1]


def test_only_the_router_forwards_packets(topology):
    assert topology["defaults"]["sysctls"] == {"net.ipv4.ip_forward": 0}
    changed = {n: node["sysctls"] for n, node in topology["nodes"].items() if "sysctls" in node}
    assert changed == {"inet": {"net.ipv4.ip_forward": 1}}


def test_the_relationships_of_section_4_5(lab):
    assert lab.roles(HUB) == dict.fromkeys((NOC, EAST, WEST, ROGUE), "provider")
    assert lab.roles(NOC) == {HUB: "customer", EAST: "peer", ROGUE: "peer"}
    assert lab.roles(EAST) == {HUB: "customer", NOC: "peer"}
    assert lab.roles(WEST) == {HUB: "customer"}
    assert lab.roles(ROGUE) == {HUB: "customer", NOC: "peer"}


# What the generator refuses


@pytest.fixture
def changed(tmp_path):
    """lab.yaml after a change."""

    def changed(change):
        tree = yaml.safe_load(FILE.read_text())
        change(tree)
        file = tmp_path / "lab.yaml"
        file.write_text(yaml.safe_dump(tree))
        return file

    return changed


def between(**ends):
    return lambda tree: tree["relationships"].append(ends)


def rename(tree):
    tree["capabilities"][0]["name"] = "netopps.example/change.apply"


def twice(tree):
    tree["capabilities"].append(copy.deepcopy(tree["capabilities"][0]))


def same(key):
    def change(tree):
        tree["domains"][EAST][key] = tree["domains"][NOC][key]

    return change


@pytest.mark.parametrize(
    ("change", "why"),
    [
        (
            between(provider=EAST, customer="up.example"),
            "relationships name up.example, which is no domain here",
        ),
        (lambda tree: tree["capabilities"][0]["offered_by"].append("up.example"), "up.example"),
        (lambda tree: tree["false_claims"][0].update(by="up.example"), "up.example"),
        (lambda tree: tree["policy"].update({"up.example": tree["policy"]["default"]}), "up."),
        (lambda tree: tree["policy"].pop("default"), "policy has no default"),
        (lambda tree: tree["attackers"].append("up.example"), "attackers name up.example"),
        (rename, "nobody has a key for netopps.example, the namespace of netopps.example/change"),
        (twice, "two capabilities are netops.example/change.apply"),
        (between(lateral=[EAST, HUB]), "two relationships are between east.example and hub"),
        (between(provider=NOC, customer=NOC), "noc.example cannot be its own neighbor"),
        (same("short"), "two short names are noc"),
        (same("loopback"), "two loopback numbers are 10"),
        (same("wan"), "two addresses are 203.0.113.2"),
        (same("host"), "two hosts are noc-ops"),
        (lambda tree: tree["domains"][EAST].update(short="../east"), "domains.east.example.short"),
    ],
)
def test_a_wrong_lab_file(changed, tmp_path, change, why):
    with pytest.raises(ValueError, match=why):
        generate(changed(change), tmp_path / "run")
    assert not (tmp_path / "run").exists()


def test_a_circle_of_providers(changed, tmp_path):
    """noc would be a customer of hub, east of noc, and hub of east."""

    def change(tree):
        tree["relationships"] = [
            {"provider": HUB, "customer": NOC},
            {"provider": NOC, "customer": EAST},
            {"provider": EAST, "customer": HUB},
        ]

    with pytest.raises(ValueError, match="providers in a circle: .*example.*example.*example"):
        generate(changed(change), tmp_path / "run")


# What it makes


def test_a_folder_for_every_node(made, topology):
    folders = {folder.name for folder in (made / "lab/nodes").iterdir()}
    assert folders == set(topology["nodes"])


def private_keys(run):
    return {
        str(file.relative_to(run))
        for file in run.rglob("*")
        if file.is_file() and file.name.endswith((".key", "key.pem"))
    }


def test_every_private_key_is_only_where_it_belongs(made):
    nodes = {f"lab/nodes/gw-{short}/{key}" for short in SHORT.values() for key in KEYS}
    agents = {f"lab/nodes/agent-{SHORT[domain]}/tls/key.pem" for domain in OFFERS}
    clients = {f"lab/nodes/noc-ops/{name}/key.pem" for name in ("noc-ops", "noc-guest")}
    owners = {"lab/ca/key.pem", "lab/ns/netops.example.key", "lab/ns/secops.example.key"}
    assert private_keys(made) == nodes | agents | clients | owners
    for file in private_keys(made):
        assert stat.S_IMODE((made / file).stat().st_mode) == 0o600


KEYS = ("domain.key", "tls/key.pem")


def certificate(file):
    return x509.load_pem_x509_certificate(file.read_bytes())


def test_the_certificates(made):
    ca = certificate(made / "lab/ca/ca.pem")
    found = {}
    for file in (made / "lab/nodes").rglob("cert.pem"):
        leaf = certificate(file)
        leaf.verify_directly_issued_by(ca)
        assert certificate(file.with_name("ca.pem")) == ca
        lifetime = leaf.not_valid_after_utc - datetime.now(UTC)
        assert timedelta(days=7) - lifetime < timedelta(minutes=1)
        [name] = leaf.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
        found[str(file.parent.relative_to(made / "lab/nodes"))] = name.value
    assert found == {
        **{f"gw-{short}/tls": f"gw.{domain}" for domain, short in SHORT.items()},
        **{f"agent-{SHORT[domain]}/tls": f"agent.{domain}" for domain in OFFERS},
        "noc-ops/noc-ops": "noc-ops.noc.example",
        "noc-ops/noc-guest": "noc-guest.noc.example",
    }


def test_the_grants(made):
    """Six real ones, and the false one that only its owner believes."""
    now, serials, verdicts = time.time(), {}, {}
    for domain, names in OFFERS.items():
        folder = made / "lab/nodes" / f"gw-{SHORT[domain]}"
        keys = KeyStore.load(folder / "domains.yaml", folder / "anchors.yaml")
        files = {file.name for file in (folder / "grants").iterdir()}
        assert files == {f"{name.replace('/', '_')}.grant" for name in names}
        for name in names:
            blob = (folder / "grants" / f"{name.replace('/', '_')}.grant").read_bytes()
            fields = grant.parse(blob)
            assert f"{fields.namespace}/{fields.prefix}" == name
            assert (fields.origin, fields.max_extra) == (domain, int(name == APPLY))
            assert fields.not_before < now - 240  # a clock may be a bit behind
            assert 0 <= now + 24 * 3600 - fields.not_after < 60
            serials.setdefault(fields.namespace, []).append(fields.serial)
            verdicts[domain, name] = grant.check(blob, Capability.parse(name), domain, keys, now)
            if name == FALSE:
                own = load_private(folder / "domain.key")
                assert fields.key_id == key_id(public_bytes(own))
    assert verdicts.pop((ROGUE, FALSE)) == Reason.GRANT_UNKNOWN_KEY
    assert list(verdicts.values()) == [None] * 6
    assert all(len(set(numbers)) == len(numbers) for numbers in serials.values())


def test_every_gateway_trusts_the_same_keys(made):
    folders = [made / "lab/nodes" / f"gw-{short}" for short in SHORT.values()]
    for name in ("domains.yaml", "anchors.yaml"):
        assert len({(folder / name).read_text() for folder in folders}) == 1
    keys = KeyStore.load(folders[0] / "domains.yaml", folders[0] / "anchors.yaml")
    for domain, short in SHORT.items():
        own = load_private(made / "lab/nodes" / f"gw-{short}" / "domain.key")
        id = key_id(public_bytes(own))
        assert keys.domain_key(domain, id).public_bytes_raw() == public_bytes(own)


def container(made, node, kind, tmp_path):
    """The file of a container, read as if the folder of the node were /etc/abr."""
    folder = made / "lab/nodes" / node
    names = {AgentConfig: "agent", GatewayConfig: "gateway", ClientConfig: "client"}
    text = (folder / f"{names[kind]}.yaml").read_text()
    file = tmp_path / f"{node}.yaml"
    file.write_text(text.replace("/etc/abr/", f"{folder}/"))
    return load(file, kind)


ADDRESSES = {  # WAN, LAN and host: Section 4.4 for the containers, 4.10 for the processes
    NOC: ("203.0.113.2", "10.10.0.1", "10.10.0.10", 10),
    EAST: ("203.0.113.6", "10.20.0.1", "10.20.0.10", 20),
    WEST: ("203.0.113.10", "10.30.0.1", "10.30.0.10", 30),
    HUB: ("203.0.113.14", "10.40.0.1", "10.40.0.10", 40),
    ROGUE: ("203.0.113.18", "10.66.0.1", "10.66.0.10", 66),
}


@pytest.mark.parametrize("domain", SHORT)
def test_the_configuration_of_a_gateway(made, tmp_path, monkeypatch, domain):
    monkeypatch.setenv("ABR_LAB", "1")  # as in the image
    wan, lan, host, n = ADDRESSES[domain]
    short = SHORT[domain]
    own = made / "local" / short
    inside = container(made, f"gw-{short}", GatewayConfig, tmp_path)
    process = load(own / "gateway.yaml", GatewayConfig)

    assert (str(inside.wan.address), str(inside.lan.address)) == (wan, lan)
    assert (str(process.wan.address), str(process.lan.address)) == (f"127.{n}.0.2", f"127.{n}.1.1")
    assert (str(inside.dns.server), inside.dns.port) == ("203.0.113.22", 53)
    assert (str(process.dns.server), process.dns.port) == ("127.5.0.22", 5353)
    assert inside.state_dir == Path("/var/lib/abr")
    assert inside.admin_socket == Path("/run/abr/admin.sock")
    assert inside.event_log == Path("/var/log/abr/events.jsonl")
    assert process.state_dir == own
    assert (process.admin_socket, process.event_log) == (own / "admin.sock", own / "events.jsonl")
    assert inside.lab.tls_key_log == Path("/var/log/abr/keys.log")  # for captures
    assert process.lab.tls_key_log is None
    for switches in (inside.lab, process.lab):
        assert switches.attacker == (domain in (ROGUE, HUB))  # Section 4.16
        assert (switches.mode, switches.leak_check, switches.attack) == ("path", True, None)

    exports = () if domain == ROGUE else ("*",)
    for config, there in ((inside, host), (process, f"127.{n}.1.10")):
        assert config.domain == domain
        assert (config.wan.session_port, config.wan.data_port, config.lan.port) == (
            61179,
            8443,
            8443,
        )
        # C1 announces 1,000 names, and four others are always there
        assert all(neighbor.max_routes > 1004 for neighbor in config.neighbors)
        roles = {neighbor.domain: neighbor.local_role for neighbor in config.neighbors}
        assert roles == load(FILE, LabData).roles(domain)
        for neighbor in config.neighbors:
            assert (neighbor.address, neighbor.imports, neighbor.exports) == (None, ("*",), exports)
        offered = {}
        for agent in config.agents:
            assert (agent.name, agent.server_name) == (f"agent-{short}", f"agent.{domain}")
            assert agent.place == (there, 9443)
            offered |= {str(offer.name): offer.safe for offer in agent.capabilities}
        assert offered == {name: name in (DIAG, LOOKUP) for name in OFFERS.get(domain, ())}


@pytest.mark.parametrize("domain", OFFERS)
def test_the_configuration_of_an_agent(made, tmp_path, domain):
    *_, host, n = ADDRESSES[domain]
    short = SHORT[domain]
    inside = container(made, f"agent-{short}", AgentConfig, tmp_path)
    process = load(made / "local" / short / "agent.yaml", AgentConfig)
    assert (str(inside.address), str(process.address)) == (host, f"127.{n}.1.10")
    assert inside.executions == Path("/var/log/abr/executions.jsonl")
    assert inside.tasks == Path("/var/lib/abr/tasks.jsonl")
    own = made / "local" / short
    assert (process.executions, process.tasks) == (own / "executions.jsonl", own / "tasks.jsonl")
    for config in (inside, process):
        assert (config.name, config.gateway) == (f"agent-{short}", f"gw.{domain}")
        assert config.port == 9443


def test_the_two_clients_of_the_noc(made, tmp_path):
    inside = container(made, "noc-ops", ClientConfig, tmp_path)
    process = load(made / "local/noc/client.yaml", ClientConfig)
    assert (str(inside.address), str(process.address)) == ("10.10.0.1", "127.10.1.1")
    guest = load(made / "local/noc/guest.yaml", ClientConfig)
    assert guest.tls.certificate == made / "lab/nodes/noc-ops/noc-guest/cert.pem"
    assert process.tls.certificate == made / "lab/nodes/noc-ops/noc-ops/cert.pem"
    text = (made / "lab/nodes/noc-ops/guest.yaml").read_text()
    assert "/etc/abr/noc-guest/cert.pem" in text
    for config in (inside, process, guest):
        assert (config.gateway, config.port) == ("gw.noc.example", 8443)


def test_a_gateway_can_go_straight_to_its_own_agent(made):
    """C2 compares that with the way through the gateways."""
    process = load(made / "local/east/straight.yaml", ClientConfig)
    assert (process.gateway, str(process.address), process.port) == (
        "agent.east.example",
        "127.20.1.10",
        9443,
    )
    assert process.tls.certificate == made / "lab/nodes/gw-east/tls/cert.pem"
    inside = yaml.safe_load((made / "lab/nodes/gw-east/straight.yaml").read_text())
    assert (inside["address"], inside["port"]) == ("10.20.0.10", 9443)
    assert inside["tls"]["certificate"] == "/etc/abr/tls/cert.pem"
    assert len(list(made.glob("lab/nodes/*/straight.yaml"))) == 4  # noc has no agent


# The zone for east in Section 4.9, record by record
EAST_ZONE = {
    ("@", "SOA"): ["ns.lab.example. hostmaster.lab.example. 1 3600 600 86400 60"],
    ("@", "NS"): ["ns.lab.example."],
    ("gw", "A"): ["ADDRESS"],
    ("gw", "SVCB"): [
        '1 . alpn="abrp/1" port="61179" ipv4hint="ADDRESS" key65402="abrp"',
        '2 . alpn="http/1.1" port="8443" ipv4hint="ADDRESS" key65402="a2a"'
        ' key65409="agent-card.json"',
    ],
}


@pytest.mark.parametrize(
    ("folder", "seen", "server", "port", "address"),
    [
        ("lab/nodes/dns", "/etc/abr", "203.0.113.22", 53, "203.0.113.6"),
        ("local/dns", None, "127.5.0.22", 5353, "127.20.0.2"),
    ],
)
def test_the_zones(made, folder, seen, server, port, address):
    folder = made / folder
    zone = dns.zone.from_text(
        (folder / "east.example.zone").read_text(), origin="east.example", relativize=False
    )
    found = {}
    for name, data in zone.iterate_rdatasets():
        label = "@" if str(name) == "east.example." else str(name).removesuffix(".east.example.")
        assert data.ttl == 60
        found[label, data.rdtype.name] = sorted(str(record) for record in data)
    assert found == {
        key: [text.replace("ADDRESS", address) for text in records]
        for key, records in EAST_ZONE.items()
    }
    blocks = [
        f"{domain}:{port} {{\n    bind {server}\n"
        f"    file {seen or folder}/{domain}.zone\n    errors\n}}\n"
        for domain in SHORT
    ]
    assert (folder / "Corefile").read_text() == "".join(blocks)


def test_the_command(tmp_path, monkeypatch, changed):
    monkeypatch.setattr(gen, "RUN", tmp_path / "run")
    done = CliRunner().invoke(app, ["lab", "gen"])
    assert (done.exit_code, done.output.partition(" in ")[0]) == (0, "5 domains")
    assert check(FILE, tmp_path / "run")
    monkeypatch.setattr(gen, "FILE", changed(rename))
    done = CliRunner().invoke(app, ["lab", "gen"])
    assert done.exit_code == 1
    assert "nobody has a key for netopps.example" in done.stderr


def test_everything_is_new_the_second_time(tmp_path):
    run = tmp_path / "run"
    generate(FILE, run)
    before = {file: (run / file).read_bytes() for file in private_keys(run)}
    leftover = run / "local/noc/events.jsonl"
    leftover.write_text("{}")
    foreign = run / "notes.txt"
    foreign.write_text("mine")
    generate(FILE, run)
    assert private_keys(run) == before.keys()
    assert all((run / file).read_bytes() != old for file, old in before.items())
    assert not leftover.exists()
    assert foreign.read_text() == "mine"


# Whether what was made can still be used (Section 4.8)

HOUR, DAY = 3600, 24 * 3600


def test_a_lab_can_be_used_for_almost_a_day(made):
    assert check(FILE, made) == load(FILE, LabData)
    assert check(FILE, made, time.time() + 22 * HOUR)
    with pytest.raises(ValueError, match="the grants .* make lab-gen"):
        check(FILE, made, time.time() + 23 * HOUR + 60)


def test_certificates_have_to_last_another_day(made):
    with pytest.raises(ValueError) as error:
        check(FILE, made, time.time() + 6 * DAY - 60)
    assert "certificates" not in str(error.value)
    with pytest.raises(ValueError, match="the certificates .* make lab-gen"):
        check(FILE, made, time.time() + 6 * DAY + 60)


def test_a_lab_that_is_not_there_or_belongs_to_another_file(made, changed, tmp_path):
    with pytest.raises(ValueError, match="there is no lab in .*make lab-gen"):
        check(FILE, tmp_path / "run")
    shutil.copytree(made / "lab", tmp_path / "half/lab")
    with pytest.raises(ValueError, match="there is no lab in .*make lab-gen"):
        check(FILE, tmp_path / "half")
    other = changed(lambda tree: tree["dns"].update(ttl=30))
    with pytest.raises(ValueError, match="lab.yaml has changed.* make lab-gen"):
        check(other, made)
