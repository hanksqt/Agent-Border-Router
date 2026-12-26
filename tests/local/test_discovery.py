"""Gateways that find each other through the real CoreDNS (Section 3.23)."""

import socket
import subprocess
import time

import pytest
import yaml
from lab import APPLY, Lab
from sessions import EAST, HOST, HUB, NOC, address, until
from stage import message, rpc

from abr import ROOT
from abr.session.fsm import State

COREDNS = ROOT / "vendor/coredns"  # make tools-coredns
SERVER = f"127.5.{HOST}", 5353
ELSEWHERE = f"127.50.{HOST}"

ZONE = """
$ORIGIN {domain}.
$TTL {ttl}
@   IN SOA   ns.lab.example. hostmaster.lab.example. 1 3600 600 86400 60
@   IN NS    ns.lab.example.
gw  IN SVCB  1 . alpn="abrp/1" port=61179 ipv4hint={at} key65402="abrp"
gw  IN SVCB  2 . alpn="http/1.1" port=8443 ipv4hint={at} key65402="a2a" key65409="agent-card.json"
"""
BLOCK = "{domain}:{port} {{\n bind {server}\n file {zone}\n errors\n}}\n"


class CoreDns:
    def __init__(self, folder):
        self.folder, self.process = folder, None

    async def says(self, places, ttl=60):
        """From now on every domain is at this address."""
        self.stop()
        blocks = ""
        for domain, at in places.items():
            zone = self.folder / f"{domain}.zone"
            zone.write_text(ZONE.format(domain=domain, at=at, ttl=ttl))
            blocks += BLOCK.format(domain=domain, server=SERVER[0], port=SERVER[1], zone=zone)
        (self.folder / "Corefile").write_text(blocks)
        self.process = subprocess.Popen(
            [COREDNS, "-conf", self.folder / "Corefile"], stdout=subprocess.DEVNULL
        )
        await until(self.answers)

    def answers(self):
        with socket.socket() as probe:
            return probe.connect_ex(SERVER) == 0

    def stop(self):
        if self.process:
            self.process.kill()
            self.process.wait()


@pytest.fixture
def dns(tmp_path):
    server = CoreDns(tmp_path)
    yield server
    server.stop()


@pytest.fixture
def lab_of(tmp_path, certificates):
    """Domains whose files have the DNS server and no address of a neighbor."""

    def lab_of(*domains):
        lab = Lab(tmp_path, certificates, *domains)
        for domain in domains:
            neighbors = yaml.safe_load(lab.file(domain).read_text())["neighbors"]
            for neighbor in neighbors:
                del neighbor["address"]
            where = {"server": SERVER[0], "port": SERVER[1]}
            lab.change(domain, dns=where, neighbors=neighbors)
        return lab

    return lab_of


def truth(*domains):
    return {domain: address(domain) for domain in domains}


async def works(client):
    answer = (await client.post(f"/cap/{APPLY}", content=rpc("SendMessage", message()))).json()
    return "result" in answer


def established(lab, domain, neighbor):
    return lab.gateway(domain).sessions.state(neighbor) is State.ESTABLISHED


async def test_neighbors_find_each_other(dns, lab_of):
    """gw-east dials gw-noc, and gw-noc needs the address of gw-east for its requests."""
    await dns.says(truth(NOC, EAST))
    async with lab_of(NOC, EAST) as lab, lab.client() as client:
        assert await works(client)
        for one, other in ((NOC, EAST), (EAST, NOC)):
            [found] = lab.events(one, "discovered")
            assert (found["neighbor"], found["address"]) == (other, address(other))
            assert (found["port"], found["data"]) == (61179, f"{address(other)}:8443")
            assert lab.events(one, "discovery_failed") == []


async def test_a_wrong_answer_ends_in_a_name_error(dns, lab_of):
    """The address of gw-hub under the name of gw-noc. TLS notices, and DNS can be wrong."""
    lab = lab_of(EAST, HUB, NOC)
    await dns.says(truth(EAST, HUB) | {NOC: address(HUB)})
    for domain in (EAST, HUB, NOC):
        lab.start(domain)
    try:
        await until(lambda: lab.events(EAST, "dial_failed") and established(lab, EAST, HUB))
        for failed in lab.events(EAST, "dial_failed"):
            assert failed["neighbor"] == NOC
            assert f"certificate is not valid for 'gw.{NOC}'" in failed["error"]
        assert not established(lab, EAST, NOC)
        await dns.says(truth(EAST, HUB, NOC))
        await until(lambda: established(lab, EAST, NOC), limit=10)
    finally:
        await lab.__aexit__()


async def test_a_neighbor_that_moves_is_found_again(dns, lab_of):
    lab = lab_of(NOC, EAST)
    await dns.says(truth(NOC, EAST), ttl=1)
    async with lab, lab.client() as client:
        assert await works(client)
        await lab.stop(EAST)
        lab.change(EAST, wan={"address": ELSEWHERE})
        await dns.says({NOC: address(NOC), EAST: ELSEWHERE}, ttl=1)
        lab.start(EAST)
        await until(lambda: lab.path(NOC) == [EAST], limit=10)
        limit = time.monotonic() + 10  # 1 s until gw-noc looks again, 5 s of a blocked next hop
        while not await works(client):
            assert time.monotonic() < limit
        assert [found["address"] for found in lab.events(NOC, "discovered")] == [
            address(EAST),
            ELSEWHERE,
        ]


async def test_without_a_dns_server_the_last_answers_go_on_working(dns, lab_of):
    await dns.says(truth(NOC, EAST))
    async with lab_of(NOC, EAST) as lab, lab.client() as client:
        dns.stop()
        for action in ("shut", "open"):
            await lab.abr(EAST, "neighbor", action, NOC)
        await until(lambda: lab.path(NOC) == [EAST], limit=10)
        [failed] = lab.events(EAST, "discovery_failed")
        assert "expired" in failed["error"]
        started = time.monotonic()
        assert await works(client)
        assert time.monotonic() - started < 1
