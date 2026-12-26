"""The agent monitor: is our own agent there, and which card does it have (Section 3.12)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from urllib.parse import urlsplit

from abr.dataplane import cards
from abr.dataplane.exchange import Lost, NotSent, Wire

EVERY = 1.0  # seconds from the start of one probe to the start of the next
TIMEOUT = 1.0
FAILURES = 3  # in a row, then it is down
SUCCESSES = 3  # in a row, then it is up again
MAX_CARD = 1024 * 1024  # octets


class AgentMonitor:
    """Probes one agent. `up` and `card` say how it is now, the callbacks when that changes."""

    def __init__(
        self,
        url: str,
        wire: Wire,
        on_up: Callable[[str], None],  # also when only the card is new
        on_down: Callable[[str], None],
    ) -> None:
        self.url = url
        self.up = False
        self.card = b""  # of the last good probe
        self._wire = wire
        self._on_up = on_up
        self._on_down = on_down
        self._good = self._bad = 0  # probes in a row
        self._needed = 1  # at the first start one good probe is enough

    async def run(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            next_probe = loop.time() + EVERY
            try:
                async with asyncio.timeout(TIMEOUT):
                    card = await self._fetch()
            except TimeoutError:
                self._missed(f"no answer within {TIMEOUT} s")
            except (NotSent, Lost, ValueError) as error:
                self._missed(str(error))
            else:
                self._passed(card)
            await asyncio.sleep(next_probe - loop.time())

    def failed_now(self, why: str) -> None:
        """A request found it out before the probes did."""
        self._good = 0
        if self.up:
            self._down(why)

    async def _fetch(self) -> bytes:
        """Raises NotSent, Lost or ValueError if there is no card."""
        exchange = await self._wire.send("GET", self.url.rstrip("/") + cards.PATH, [])
        raw = await exchange.read()
        if exchange.status != 200:
            raise ValueError(f"HTTP {exchange.status}")
        if len(raw) > MAX_CARD:
            raise ValueError("the card has more than 1 MiB")
        cards.parse(raw)
        return raw

    def _passed(self, card: bytes) -> None:
        self._bad = 0
        self._good += 1
        new, self.card = card != self.card, card
        if self.up and new:
            self._on_up("new card")
        elif not self.up and self._good >= self._needed:
            self.up = True
            self._on_up("answers")

    def _missed(self, why: str) -> None:
        self._good = 0
        self._bad += 1
        if self.up and self._bad >= FAILURES:
            self._down(why)

    def _down(self, why: str) -> None:
        self.up = False
        self._needed = SUCCESSES
        self._on_down(why)
        self._wire.gone(urlsplit(self.url).hostname or "")  # nobody has to wait for it any more
