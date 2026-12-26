"""Finding a neighbor through DNS (Section 3.23), against a small DNS server on loopback."""

import asyncio
import io
import json
import time

import dns.message
import dns.rcode
import dns.resolver
import dns.rrset
import pytest
from sessions import EAST, HOST, until

from abr import discovery
from abr.config import Dns, Neighbor
from abr.discovery import Discovery, Endpoints
from abr.events import EventLog

SERVER = f"127.5.{HOST}"
# Both records of Section 3.23
ABRP = '1 . alpn="abrp/1" port=61179 ipv4hint=203.0.113.6 key65402="abrp"'
A2A = '2 . alpn="http/1.1" port=8443 ipv4hint=203.0.113.6 key65402="a2a" key65409="agent-card.json"'
FOUND = Endpoints(("203.0.113.6", 61179), ("203.0.113.6", 8443), 60)


class Server(asyncio.DatagramProtocol):
    """Answers every question for SVCB records with what a test wants."""

    def __init__(self):
        self.records, self.ttl = [ABRP, A2A], 60
        self.rcode = dns.rcode.NOERROR
        self.lost = 0  # questions that never arrive
        self.asked = []

    def connection_made(self, transport):
        self.transport = transport
        self.port = transport.get_extra_info("sockname")[1]

    def datagram_received(self, data, address):
        question = dns.message.from_wire(data)
        self.asked.append((address[0], str(question.question[0])))
        if self.lost:
            self.lost -= 1
            return
        answer = dns.message.make_response(question)
        answer.set_rcode(self.rcode)
        if self.records and self.rcode == dns.rcode.NOERROR:
            name = question.question[0].name
            answer.answer.append(dns.rrset.from_text(name, self.ttl, "IN", "SVCB", *self.records))
        self.transport.sendto(answer.to_wire(want_shuffle=False), address)


@pytest.fixture
async def server():
    loop = asyncio.get_running_loop()
    transport, server = await loop.create_datagram_endpoint(Server, local_addr=(SERVER, 0))
    yield server
    transport.close()


@pytest.fixture
def ask(server):
    """The discovery of gw-noc, which has one neighbor."""

    def ask(address=None, **settings):
        neighbor = Neighbor(domain=EAST, local_role="peer", address=address)
        where = Dns(server=SERVER, port=server.port, **settings)
        found = Discovery([neighbor], where, "127.0.0.3", EventLog("noc.example", io.StringIO()))
        found.log = lambda: [json.loads(line) for line in log(found).splitlines()]
        return found

    return ask


def log(found):
    return found._events._stream.getvalue()


@pytest.mark.parametrize("records", [[ABRP, A2A], [A2A, ABRP]])
async def test_both_records_of_a_neighbor(server, ask, records):
    server.records = records
    noc = ask()
    assert await noc.find(EAST) == FOUND
    assert await noc.data(EAST) == FOUND.data
    assert server.asked == [("127.0.0.3", "gw.east.example. IN SVCB")]
    [event] = noc.log()
    assert event.pop("t")
    assert event == {
        "ev": "discovered",
        "domain": "noc.example",
        "neighbor": EAST,
        "address": "203.0.113.6",
        "port": 61179,
        "data": "203.0.113.6:8443",
        "ttl": 60,
    }


async def test_the_lowest_number_comes_first(server, ask):
    second = [ABRP.replace("1 .", "9 .").replace("61179", "9"), A2A.replace("2 .", "8 .")]
    first = [ABRP, A2A.replace("8443", "443")]
    for records in (first + second, second + first):
        server.records = records
        assert await ask().find(EAST) == Endpoints(FOUND.session, ("203.0.113.6", 443), 60)


async def test_another_number_for_the_protocol(server, ask):
    server.records = [record.replace("key65402", "key65333") for record in (ABRP, A2A)]
    assert await ask(protocol_key=65333).find(EAST) == FOUND
    with pytest.raises(OSError, match="gw.east.example has no usable SVCB record for abrp"):
        await ask().find(EAST)


USELESS = {
    "no port": ("port=61179 ", ""),
    "no address": ("ipv4hint=203.0.113.6 ", ""),
    "no protocol": (' key65402="abrp"', ""),
    "an empty protocol": ('key65402="abrp"', "key65402"),
    "another protocol": ('key65402="abrp"', 'key65402="mcp"'),
    "no alpn": ('alpn="abrp/1" ', ""),
    "a newer version": ("abrp/1", "abrp/2"),
    "something we do not know is mandatory": ("1 .", "1 . mandatory=port,key65401 key65401=x"),
    "an alias": (ABRP, "0 gw.hub.example."),
}


@pytest.mark.parametrize("change", USELESS.values(), ids=USELESS)
async def test_a_record_that_cannot_be_used(server, ask, change):
    server.records = [ABRP.replace(*change), A2A]
    with pytest.raises(OSError, match="gw.east.example has no usable SVCB record for abrp"):
        await ask().find(EAST)
    good = ABRP.replace("1 .", "3 .")
    server.records.append(good)
    assert await ask().find(EAST) == FOUND


async def test_the_other_side_is_needed_too(server, ask):
    server.records = [ABRP]
    with pytest.raises(OSError, match="gw.east.example has no usable SVCB record for a2a"):
        await ask().find(EAST)


async def test_mandatory_parameters_that_we_know(server, ask):
    server.records = [
        record.replace(" . ", " . mandatory=alpn,port,ipv4hint,key65402 ") for record in (ABRP, A2A)
    ]
    assert await ask().find(EAST) == FOUND


async def test_without_an_answer_the_last_one_has_to_do(server, ask):
    noc = ask()
    server.rcode = dns.rcode.NXDOMAIN
    with pytest.raises(OSError, match="does not exist: gw.east.example"):
        await noc.find(EAST)
    with pytest.raises(OSError, match="does not exist: gw.east.example"):
        await noc.data(EAST)
    server.rcode = dns.rcode.NOERROR
    await noc.find(EAST)
    server.records = []
    assert await noc.find(EAST) == FOUND
    server.records = [ABRP.replace("61179", "1"), A2A.replace("8443", "2")]
    assert (await noc.find(EAST)).session == ("203.0.113.6", 1)
    assert await noc.data(EAST) == ("203.0.113.6", 2)
    failed, found = "discovery_failed", "discovered"
    assert [event["ev"] for event in noc.log()] == [failed, failed, found, failed, found]
    assert noc.log()[0]["neighbor"] == EAST
    assert "does not exist: gw.east.example" in noc.log()[0]["error"]


async def test_the_same_answer_again_is_no_news(server, ask):
    noc = ask()
    await noc.find(EAST)
    server.ttl = 30
    assert (await noc.find(EAST)).ttl == 30
    assert len(noc.log()) == 1


async def test_two_lookups_at_once_are_one_discovery(server, ask):
    """At the start the session, the first request and `watch` can all ask."""
    noc = ask()
    assert await asyncio.gather(noc.find(EAST), noc.find(EAST)) == [FOUND, FOUND]
    assert [event["ev"] for event in noc.log()] == ["discovered"]


async def test_a_lookup_that_fails_uses_what_another_one_has_found(server, ask):
    server.lost = 1
    noc = ask()
    slow = asyncio.create_task(noc.find(EAST))  # its question gets lost
    await until(lambda: server.asked)
    assert await noc.find(EAST) == FOUND
    server.rcode = dns.rcode.NXDOMAIN
    assert await slow == FOUND


async def test_a_silent_server_costs_two_seconds(server, ask):
    server.lost = 100
    started = time.monotonic()
    with pytest.raises(OSError, match="expired"):
        await ask().find(EAST)
    assert 1.9 < time.monotonic() - started < 3


async def test_a_lost_packet_is_no_failure(server, ask):
    server.lost = 1
    noc = ask()
    assert await noc.find(EAST) == FOUND
    assert len(server.asked) == 2


async def test_a_configured_address_needs_no_question(server, ask):
    noc = ask(address="198.51.100.7")
    assert await noc.find(EAST) == Endpoints(("198.51.100.7", 61179), ("198.51.100.7", 8443), 0)
    assert await noc.data(EAST) == ("198.51.100.7", 8443)
    assert (server.asked, noc.log()) == ([], [])


async def test_the_dns_settings_of_the_system_do_not_count(server, ask, monkeypatch):
    def read(resolver, file):
        raise AssertionError(f"reads {file}")

    monkeypatch.setattr(dns.resolver.BaseResolver, "read_resolv_conf", read)
    assert await ask().find(EAST) == FOUND


async def test_requests_do_not_ask_again(server, ask):
    noc = ask()
    assert await noc.data(EAST) == FOUND.data
    assert await noc.data(EAST) == FOUND.data
    assert len(server.asked) == 1


@pytest.fixture
def waits(monkeypatch):
    """How long `watch` sleeps. It ends at the second time."""
    waits = []

    async def sleep(seconds):
        waits.append(seconds)
        if len(waits) == 2:
            raise asyncio.CancelledError

    monkeypatch.setattr(discovery, "sleep", sleep)
    return waits


@pytest.mark.parametrize(("ttl", "wait"), [(7, 7), (0, 1), (2**31 - 1, 60)])
async def test_it_looks_again_when_an_answer_gets_old(server, ask, waits, ttl, wait):
    server.ttl = ttl
    with pytest.raises(asyncio.CancelledError):
        await ask().watch(EAST)
    assert waits == [wait, wait]
    assert len(server.asked) == 2


async def test_it_looks_again_soon_while_nothing_is_known(server, ask, waits):
    server.rcode = dns.rcode.NXDOMAIN
    with pytest.raises(asyncio.CancelledError):
        await ask().watch(EAST)
    assert waits == [1, 1]
