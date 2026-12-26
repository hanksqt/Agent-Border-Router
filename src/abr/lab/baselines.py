"""Doing it without ABRP, or without one of its rules, to compare the results (Section 4.16).

Gateways, agents and load stay the same. Only the next hop comes from somewhere else (B1 and B2), or
one rule of Section 3.20 is missing (D1 and D3), or there are many more names (C1).
"""

from __future__ import annotations

import math
import re
from dataclasses import replace

from starlette.requests import Request

from abr.core.checks import CoreConfig
from abr.crypto.grant import parse
from abr.crypto.keys import KeyStore
from abr.dataplane import cards, forward
from abr.dataplane.errors import Code, Failed
from abr.lab import attacks
from abr.names import Capability
from abr.wire.messages import Role


class Core(attacks.Core):
    """Keeps what the directory has said, and can offer more names than there are."""

    _directory = "", -math.inf  # a provider, and until when nobody asks again

    def reconfigure(self, config: CoreConfig, keys: KeyStore) -> None:
        super().reconfigure(config, keys)
        if self.lab().next_hop_source == "abrp":  # the next experiment begins with an empty cache
            self._directory = Core._directory

    def provider(self) -> str:
        """Who gets a request, whatever the routes say."""
        lab, now = self.lab(), self._clock.time()
        if lab.next_hop_source == "static":
            return lab.providers[0]
        if now >= self._directory[1]:
            self._directory = lab.providers[0], now + lab.directory_ttl
        return self._directory[0]

    def local_up(self, name: Capability, grant: bytes, safe: bool, card_digest: bytes) -> None:
        super().local_up(name, grant, safe, card_digest)
        for old in self._extra(name):
            super().local_down(old)
        for number in range(self.lab().extra if parse(grant).max_extra else 0):
            super().local_up(Capability.parse(f"{name}.x{number}"), grant, safe, card_digest)

    def local_down(self, name: Capability) -> None:
        for one in [name, *self._extra(name)]:
            super().local_down(one)

    def _extra(self, name: Capability) -> list[Capability]:
        pattern = re.compile(rf"{re.escape(str(name))}\.x[0-9]+")
        return [one for one in self._local if pattern.fullmatch(str(one))]


class Forwarder(attacks.Forwarder):
    _core: Core

    def _read(
        self, request: Request, side: forward.Side, received: float, tried: list[str]
    ) -> forward.Asked:
        asked = super()._read(request, side, received, tried)
        if self._core.lab().no_start_limit:
            asked.start_by = None
        return asked

    def _look(self, name: Capability, origin: str | None = None) -> forward.Hop | None:
        lab = self._core.lab()
        if lab.next_hop_source == "abrp" or origin == self._domain:
            hop = super()._look(name, origin)
            return replace(hop, safe=True) if hop and lab.naive_retry else hop
        origin = origin or self._core.provider()
        roles = {domain: one.role for domain, one in self._core.config.neighbors.items()}
        # Whoever is no neighbor is reached through our own provider, as with a default route
        above = [domain for domain, role in roles.items() if role is Role.CUSTOMER]
        for via in [origin] if origin in roles else above:
            return forward.Hop(name, origin, via, f"https://gw.{via}/fwd/{name}", False, b"")
        return None

    async def _checked_card(self, asked: forward.Asked) -> bytes:
        if self._core.lab().next_hop_source == "abrp":
            return await super()._checked_card(asked)
        if hop := self._look(asked.name):  # nobody has signed a digest that we could check
            return cards.client_card(await self._raw_card(asked, hop), asked.name, self._base_url)
        raise Failed(Code.NO_ROUTE)
