"""Where the gateway of a neighbor is, from its SVCB records (Section 3.23).

DNS is only a phone book here. Whoever answers at an address still has to show the certificate.
"""

from __future__ import annotations

from asyncio import sleep
from collections.abc import Iterable
from contextlib import suppress
from typing import NamedTuple

from dns.asyncresolver import Resolver
from dns.exception import DNSException
from dns.rdtypes.IN.SVCB import SVCB
from dns.rdtypes.svcbbase import ParamKey

from abr.config import DATA_PORT, SESSION_PORT, Dns, Neighbor
from abr.core.rib import Events

LIMIT = 2.0  # seconds for one lookup
TRY = 0.5  # seconds until the question is sent again, because packets get lost
OLDEST = 60.0  # seconds an answer is used without another look, even if its TTL is longer

# What the private parameter says, and the ALPN that has to come with it
ALPN = {b"abrp": b"abrp/1", b"a2a": b"http/1.1"}


class Endpoints(NamedTuple):
    session: tuple[str, int]  # address and port for ABRP
    data: tuple[str, int]  # and for requests
    ttl: int


def _at(address: str) -> Endpoints:
    """What a configured address stands for: the usual ports, and nothing to ask."""
    return Endpoints((address, SESSION_PORT), (address, DATA_PORT), 0)


class Discovery:
    """Requests only read what is known here, so a DNS server that is down costs them no time."""

    def __init__(
        self,
        neighbors: Iterable[Neighbor],
        dns: Dns | None,  # not needed if every neighbor has an address in the configuration
        source: str,  # our address on the WAN side
        events: Events,
    ) -> None:
        self._fixed = {n.domain: _at(str(n.address)) for n in neighbors if n.address}
        self._known: dict[str, Endpoints] = {}
        self._source = source
        self._events = events
        self._resolver = Resolver(configure=False)  # never what /etc/resolv.conf says
        if dns:
            self._resolver.nameservers = [str(dns.server)]
            self._resolver.port = dns.port
            self._resolver.timeout = TRY
            self._key = dns.protocol_key

    async def find(self, domain: str) -> Endpoints:
        """Asks before every dial. If that fails, the last known answer has to do.

        Raises OSError if there is none.
        """
        if domain in self._fixed:
            return self._fixed[domain]
        try:
            found = await self._ask(f"gw.{domain}")
        except (DNSException, LookupError) as error:
            self._events.write("discovery_failed", neighbor=domain, error=str(error))
            if domain not in self._known:
                raise OSError(str(error)) from error
            return self._known[domain]
        before = self._known.get(domain)  # not sooner, another lookup may have been faster
        self._known[domain] = found
        if before is None or before[:2] != found[:2]:
            (address, port), data = found.session, "{}:{}".format(*found.data)
            self._events.write(
                "discovered", neighbor=domain, address=address, port=port, data=data, ttl=found.ttl
            )
        return found

    async def data(self, domain: str) -> tuple[str, int]:
        """Where its requests go. Only the first one of all may have to wait."""
        known = self._fixed.get(domain) or self._known.get(domain) or await self.find(domain)
        return known.data

    async def watch(self, domain: str) -> None:
        """Looks again when an answer gets old. A session can last long without another dial."""
        while True:
            seconds = 0.0
            with suppress(OSError):
                seconds = (await self.find(domain)).ttl
            await sleep(min(max(seconds, 1), OLDEST))

    async def _ask(self, host: str) -> Endpoints:
        answer = await self._resolver.resolve(
            f"{host}.", "SVCB", source=self._source, lifetime=LIMIT
        )
        places: dict[bytes, tuple[str, int]] = {}
        for record in sorted(answer, key=lambda record: record.priority):
            if usable := self._read(record):
                places.setdefault(*usable)
        for protocol in ALPN:
            if protocol not in places:
                raise LookupError(f"{host} has no usable SVCB record for {protocol.decode()}")
        return Endpoints(places[b"abrp"], places[b"a2a"], answer.ttl)

    def _read(self, record: SVCB) -> tuple[bytes, tuple[str, int]] | None:
        """The protocol and the place. None if we have to ignore this record (RFC 9460)."""
        needed = (self._key, ParamKey.ALPN, ParamKey.IPV4HINT, ParamKey.PORT)
        protocol, alpn, hint, port = (record.params.get(key) for key in needed)
        mandatory = record.params.get(ParamKey.MANDATORY)
        if mandatory and not set(mandatory.keys) <= set(needed):
            return None
        if not (protocol and alpn and hint and port) or ALPN.get(protocol.value) not in alpn.ids:
            return None
        return protocol.value, (hint.addresses[0], port.port)
