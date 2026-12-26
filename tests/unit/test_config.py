"""The configuration files (Section 4.11): every key, and every way to get one wrong."""

import copy
import re
from ipaddress import IPv4Address
from pathlib import Path

import pytest
import yaml

from abr.config import AgentConfig, GatewayConfig, load
from abr.core.checks import Mode, Policy
from abr.names import Capability
from abr.wire.messages import Role

FILES = ("cert.pem", "key.pem", "ca.pem", "domain.key", "anchors.yaml", "domains.yaml", "a.grant")

# What must be there, and nothing else
SMALL = """
domain: east.example
wan: {address: 203.0.113.6}
lan: {address: 10.20.0.1}
tls: {certificate: DIR/cert.pem, key: DIR/key.pem, ca: DIR/ca.pem}
domain_key: DIR/domain.key
trust: {anchors: DIR/anchors.yaml, domains: DIR/domains.yaml}
neighbors:
  - {domain: hub.example, local_role: customer, address: 203.0.113.14}
agents:
  - name: agent-east
    url: https://10.20.0.10:9443/
    server_name: agent.east.example
    capabilities:
      - {name: netops.example/change.apply, grant: DIR/a.grant}
"""

AGENT = """
name: agent-east
gateway: gw.east.example
address: 10.20.0.10
tls: {certificate: DIR/cert.pem, key: DIR/key.pem, ca: DIR/ca.pem}
executions: DIR/executions.jsonl
tasks: DIR/tasks.jsonl
"""


@pytest.fixture(autouse=True)
def no_lab(monkeypatch):
    monkeypatch.delenv("ABR_LAB", raising=False)


@pytest.fixture
def folder(tmp_path):
    for name in FILES:
        (tmp_path / name).touch()
    return tmp_path


@pytest.fixture
def read(folder):
    """Reads a file with these changes: a path like wan.data_port, and its value or None."""

    def read(kind=GatewayConfig, text=SMALL, **changes):
        tree = yaml.safe_load(text.replace("DIR", str(folder)))
        for path, value in changes.items():
            *way, last = [int(part) if part.isdigit() else part for part in path.split(".")]
            node = tree
            for part in way:
                node = node.setdefault(part, {}) if isinstance(node, dict) else node[part]
            if value is None:
                del node[last]
            elif isinstance(node, list):
                node[last : last + 1] = [copy.deepcopy(value)]  # one more is allowed
            else:
                node[last] = copy.deepcopy(value)
        file = folder / "config.yaml"
        file.write_text(yaml.safe_dump(tree))
        return load(file, kind)

    return read


def problems(error):
    """The lines after the name of the file."""
    return [line.strip() for line in str(error.value).splitlines()[1:]]


def test_the_defaults(read, folder):
    config = read()
    assert (config.wan.session_port, config.wan.data_port, config.lan.port) == (61179, 8443, 8443)
    assert (config.hold_time, config.route_lifetime, config.request_start_limit) == (3, 60, 10)
    assert config.state_dir == Path("/var/lib/abr")
    assert config.admin_socket == Path("/run/abr/admin.sock")
    assert (config.event_log, config.lab, config.dns) == (None, None, None)
    [neighbor] = config.neighbors
    assert neighbor.policy == Policy(Role.CUSTOMER, imports=(), exports=(), prefer=0)
    assert neighbor.max_routes == 1000
    [agent] = config.agents
    [capability] = agent.capabilities
    assert capability.name == Capability.parse("netops.example/change.apply")
    assert capability.safe is False


def test_a_neighbor_needs_an_address_or_a_dns_server(read):
    with pytest.raises(ValueError) as error:
        read(**{"neighbors.0.address": None})
    assert problems(error) == [
        "hub.example has no address, and there is no dns.server to ask",
    ]
    config = read(**{"neighbors.0.address": None, "dns.server": "203.0.113.22"})
    assert (config.neighbors[0].address, config.dns.server) == (None, IPv4Address("203.0.113.22"))
    assert (config.dns.port, config.dns.protocol_key) == (53, 65402)


def test_every_key(read, folder):
    config = read(
        **{
            "wan.session_port": 1,
            "wan.data_port": 65535,
            "lan.port": 3,
            "hold_time": 9,
            "route_lifetime": 10,
            "request_start_limit": 2.5,
            "dns.server": "127.5.0.22",
            "dns.port": 5353,
            "dns.protocol_key": 65280,
            "state_dir": "state",
            "admin_socket": "admin.sock",
            "event_log": "events.jsonl",
            "neighbors.0.local_role": "provider",
            "neighbors.0.import": ["*"],
            "neighbors.0.export": ["netops.example/", "secops.example/ioc.lookup"],
            "neighbors.0.prefer": 99,
            "neighbors.0.max_routes": 1,
            "agents.0.capabilities.0.safe": True,
        }
    )
    assert (config.domain, config.domain_key) == ("east.example", folder / "domain.key")
    assert config.wan.address == IPv4Address("203.0.113.6")
    assert config.lan.address == IPv4Address("10.20.0.1")
    assert (config.wan.session_port, config.wan.data_port, config.lan.port) == (1, 65535, 3)
    assert (config.hold_time, config.route_lifetime, config.request_start_limit) == (9, 10, 2.5)
    assert (config.state_dir, config.admin_socket) == (Path("state"), Path("admin.sock"))
    assert config.event_log == Path("events.jsonl")
    assert (config.dns.server, config.dns.port) == (IPv4Address("127.5.0.22"), 5353)
    assert config.dns.protocol_key == 65280
    assert config.trust.anchors == folder / "anchors.yaml"
    assert config.trust.domains == folder / "domains.yaml"
    assert config.tls.certificate == folder / "cert.pem"
    assert (config.tls.key, config.tls.ca) == (folder / "key.pem", folder / "ca.pem")
    [neighbor] = config.neighbors
    assert (neighbor.domain, neighbor.max_routes) == ("hub.example", 1)
    assert neighbor.address == IPv4Address("203.0.113.14")
    exports = ("netops.example/", "secops.example/ioc.lookup")
    assert neighbor.policy == Policy(Role.PROVIDER, ("*",), exports, 99)
    [agent] = config.agents
    assert (agent.name, agent.server_name) == ("agent-east", "agent.east.example")
    assert (agent.url, agent.place) == ("https://10.20.0.10:9443/", ("10.20.0.10", 9443))
    assert (agent.capabilities[0].grant, agent.capabilities[0].safe) == (folder / "a.grant", True)


def test_a_gateway_without_neighbors_or_agents(read):
    config = read(neighbors=None, agents=None)
    assert (config.neighbors, config.agents) == ((), ())


@pytest.mark.parametrize(
    "path",
    [
        "holdtime",
        "wan.port",
        "lan.data_port",
        "tls.password",
        "trust.anchor",
        "neighbors.0.exports",
        "agents.0.server-name",
        "agents.0.capabilities.0.save",
    ],
)
def test_an_unknown_key(read, path):
    with pytest.raises(ValueError) as error:
        read(**{path: 1})
    assert problems(error) == [f"{path}: Extra inputs are not permitted"]


@pytest.mark.parametrize(
    "path",
    [
        "domain",
        "wan",
        "wan.address",
        "lan",
        "lan.address",
        "tls",
        "tls.certificate",
        "tls.key",
        "tls.ca",
        "domain_key",
        "trust",
        "trust.anchors",
        "trust.domains",
        "neighbors.0.domain",
        "neighbors.0.local_role",
        "agents.0.name",
        "agents.0.url",
        "agents.0.server_name",
        "agents.0.capabilities",
        "agents.0.capabilities.0.name",
        "agents.0.capabilities.0.grant",
    ],
)
def test_a_missing_key(read, path):
    with pytest.raises(ValueError) as error:
        read(**{path: None})
    assert problems(error) == [f"{path}: Field required"]


@pytest.mark.parametrize(
    "path",
    [
        "tls.certificate",
        "tls.key",
        "tls.ca",
        "domain_key",
        "trust.anchors",
        "trust.domains",
        "agents.0.capabilities.0.grant",
    ],
)
def test_a_missing_file(read, path):
    with pytest.raises(ValueError) as error:
        read(**{path: "/nowhere"})
    assert problems(error) == [f"{path}: Path does not point to a file"]


@pytest.mark.parametrize(
    ("path", "value"),
    [
        ("domain", "East.example"),
        ("domain", 5),
        ("wan.address", "gw.east.example"),
        ("wan.address", "2001:db8::1"),
        ("wan.session_port", 0),
        ("wan.data_port", 65536),
        ("lan.address", "10.20.0.0/24"),
        ("lan.port", "https"),
        ("hold_time", 2),
        ("hold_time", 65536),
        ("route_lifetime", 9),
        ("route_lifetime", 3601),
        ("request_start_limit", 0),
        ("request_start_limit", float("inf")),
        ("request_start_limit", float("nan")),
        ("neighbors.0.domain", "hub_example"),
        ("neighbors.0.local_role", "friend"),
        ("neighbors.0.prefer", 100),
        ("neighbors.0.prefer", -1),
        ("neighbors.0.max_routes", 0),
        ("neighbors.0.address", "hub"),
        ("dns", {"server": "ns.lab.example"}),
        ("dns", {"server": "203.0.113.22", "port": 0}),
        ("dns", {"server": "203.0.113.22", "protocol_key": 4}),
        ("dns", {"server": "203.0.113.22", "protocol_key": 65535}),
        ("agents.0.url", "http://10.20.0.10:9443/"),
        ("agents.0.url", "https://agent.east.example:9443/"),
        ("agents.0.url", "https://10.20.0.10:99999/"),
        ("agents.0.url", "https://user@10.20.0.10:9443/"),
        ("agents.0.url", "https://10.20.0.10:9443/?a=b"),
        ("agents.0.url", "https://10.20.0.10:9443/#a"),
        ("agents.0.server_name", "agent"),
        ("agents.0.capabilities.0.name", "change.apply"),
        ("agents.0.capabilities.0.name", 5),
        ("agents.0.capabilities.0.safe", "perhaps"),
    ],
)
def test_a_wrong_value(read, path, value):
    with pytest.raises(ValueError) as error:
        read(**{path: value})
    [problem] = problems(error)
    assert re.match(rf"{path}(\.\w+)?: ", problem)


@pytest.mark.parametrize("entry", ["", "netops", "netops.example/change.", "netops.example/*", "/"])
@pytest.mark.parametrize("which", ["import", "export"])
def test_a_wrong_entry_in_a_list(read, which, entry):
    with pytest.raises(ValueError) as error:
        read(**{f"neighbors.0.{which}": ["*", entry]})
    [problem] = problems(error)
    assert problem.startswith(f"neighbors.0.{which}.1: ")


def test_a_list_has_to_be_a_list(read):
    """`export: "*"` must not become a list of letters."""
    with pytest.raises(ValueError, match=r"neighbors\.0\.export: Input should be a valid tuple"):
        read(**{"neighbors.0.export": "*"})


NEIGHBOR = {"domain": "hub.example", "local_role": "peer", "address": "203.0.113.2"}
OTHER = {"name": "netops.example/diag.path"}


def test_things_that_do_not_fit_together(read, folder):
    grant = str(folder / "a.grant")
    apply = {"name": "netops.example/change.apply", "grant": grant}
    agent = {
        "name": "second",
        "url": "https://10.20.0.11/",
        "server_name": "agent2.east.example",
        "capabilities": [OTHER | {"grant": grant}],
    }
    _, second = read(**{"agents.1": agent}).agents
    assert second.place == ("10.20.0.11", 443)
    for wrong, why in [
        ({"neighbors.1": NEIGHBOR}, "two neighbors are hub.example"),
        ({"neighbors.0.domain": "east.example"}, "east.example cannot be its own neighbor"),
        (
            {"agents.1": agent | {"capabilities": [apply]}},
            "two agents offer netops.example/change.apply",
        ),
        (
            {"agents.1": agent | {"server_name": "agent.east.example"}},
            "two hosts are agent.east.example",
        ),
        ({"agents.0.server_name": "gw.hub.example"}, "two hosts are gw.hub.example"),
    ]:
        with pytest.raises(ValueError) as error:
            read(**wrong)
        assert problems(error) == [why]


def test_lab_switches_need_the_lab(read, monkeypatch):
    switches = {"lab.mode": "off", "lab.leak_check": False, "lab.tls_key_log": "keys.txt"}
    with pytest.raises(ValueError, match="ABR_LAB=1"):
        read(**switches)
    with pytest.raises(ValueError, match="ABR_LAB=1"):
        read(lab={})
    monkeypatch.setenv("ABR_LAB", "0")
    with pytest.raises(ValueError, match="ABR_LAB=1"):
        read(**switches)
    monkeypatch.setenv("ABR_LAB", "1")
    lab = read(**switches).lab
    assert (lab.mode, lab.leak_check, lab.tls_key_log) == (Mode.OFF, False, Path("keys.txt"))
    lab = read(lab={}).lab
    assert (lab.mode, lab.leak_check, lab.tls_key_log) == (Mode.PATH, True, None)
    assert not lab.plain_lan
    with pytest.raises(ValueError, match="lab.mode"):
        read(**{"lab.mode": "maybe"})


def test_the_switches_for_attacks(read, monkeypatch):
    monkeypatch.setenv("ABR_LAB", "1")
    lab = read(lab={}).lab
    assert (lab.imports, lab.longest_match_everywhere) == ({}, False)
    assert (lab.attacker, lab.attack) == (False, None)
    lab = read(
        lab={"attacker": True, "attack": "H1b", "imports": {"e.example": ["e.example/"]}}
    ).lab
    assert (lab.attacker, lab.attack, lab.imports) == (True, "H1b", {"e.example": ("e.example/",)})
    for wrong, why in [
        (
            {"attack": "H1"},
            "lab: this gateway has no attack tool, its file does not say attacker: true",
        ),
        ({"attack": "H9", "attacker": True}, "lab.attack: Input should be 'H0', 'H1'"),
        ({"imports": {"e.example": ["nonsense"]}}, "lab.imports.e.example.0: not a capability"),
    ]:
        with pytest.raises(ValueError, match=re.escape(why)):
            read(lab=wrong)


def test_the_switches_for_baselines(read, monkeypatch):
    monkeypatch.setenv("ABR_LAB", "1")
    lab = read(lab={}).lab
    assert (lab.next_hop_source, lab.providers, lab.directory_ttl) == ("abrp", (), 30)
    assert (lab.naive_retry, lab.no_start_limit, lab.extra) == (False, False, 0)
    lab = read(lab={"next_hop_source": "directory", "providers": ["e.example"]}).lab
    assert (lab.next_hop_source, lab.providers) == ("directory", ("e.example",))
    for wrong, why in [
        ({"next_hop_source": "static"}, "lab: next_hop_source static needs providers"),
        ({"next_hop_source": "dns"}, "lab.next_hop_source: Input should be 'abrp', 'static'"),
        ({"providers": ["E.example"]}, "lab.providers.0: "),
        ({"directory_ttl": 0}, "lab.directory_ttl: "),
        ({"extra": 10_001}, "lab.extra: "),
    ]:
        with pytest.raises(ValueError, match=re.escape(why)):
            read(lab=wrong)


def test_all_problems_at_once(read, folder):
    with pytest.raises(ValueError) as error:
        read(**{"wan.address": None, "hold_time": 1, "tls.key": "/nowhere"})
    assert str(error.value).splitlines()[0] == f"{folder}/config.yaml:"
    assert [problem.partition(":")[0] for problem in problems(error)] == [
        "wan.address",
        "tls.key",
        "hold_time",
    ]


@pytest.mark.parametrize("text", ["", "[]", "east.example", "a: [", "a: b: c", "\0"])
def test_what_is_no_configuration(folder, text):
    file = folder / "config.yaml"
    file.write_text(text)
    with pytest.raises(ValueError, match=str(file)):
        load(file, GatewayConfig)


def test_a_file_that_is_no_text(folder):
    file = folder / "config.yaml"
    file.write_bytes(b"\xff\xfe\x00")
    with pytest.raises(ValueError, match=str(file)):
        load(file, GatewayConfig)


def test_no_such_file(folder):
    with pytest.raises(FileNotFoundError):
        load(folder / "nothing.yaml", GatewayConfig)


def test_an_agent(read, folder):
    config = read(AgentConfig, AGENT)
    assert (config.name, config.gateway) == ("agent-east", "gw.east.example")
    assert (config.address, config.port) == (IPv4Address("10.20.0.10"), 9443)
    assert (config.executions, config.tasks) == (
        folder / "executions.jsonl",
        folder / "tasks.jsonl",
    )
    with pytest.raises(ValueError, match="gateways: Extra inputs"):
        read(AgentConfig, AGENT, gateways="all")
    with pytest.raises(ValueError, match="gateway: Field required"):
        read(AgentConfig, AGENT, gateway=None)
