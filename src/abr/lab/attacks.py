"""The attack tool (Section 4.16): another routing core and another forwarder for the lab.

They do what the normal ones do until somebody changes a switch. A gateway takes them only if its
file has a `lab` section, and it refuses such a file without ABR_LAB=1 in its environment.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import replace

from starlette.requests import Request
from starlette.responses import Response

from abr.config import Lab
from abr.core.checks import CoreConfig
from abr.core.rib import Clock, Events, RoutingCore
from abr.crypto.keys import KeyStore
from abr.crypto.path import extend
from abr.dataplane import forward
from abr.names import Capability
from abr.wire.messages import Direction, Route, Update


class Core(RoutingCore):
    """Says something else than the normal core in one place, so new sessions hear it too, it is
    sent again before its lifetime ends, and it is taken back when the attack ends.
    """

    def __init__(
        self,
        lab: Callable[[], Lab],  # the switches now
        config: CoreConfig,
        keys: KeyStore,
        clock: Clock,
        events: Events,
    ) -> None:
        super().__init__(config, keys, clock, events)
        self.lab = lab

    def next_update(self, domain: str) -> Update | None:
        update, attack = super().next_update(domain), self.lab().attack
        while attack == "H4" and update and update.withdrawn:
            update = super().next_update(domain)
        if attack == "H3b" and update and update.route:
            before = replace(update.route, path=update.route.path[:-1])
            config = self.config  # with the last hop downwards it does not look like a leak
            wrong = extend(config.private, before, config.domain, Direction.DOWN, domain)
            return Update(route=wrong)
        return update

    def _export(self, domain: str, name: Capability) -> Route | None:
        lie = self._lie()
        if lie and lie.capability == name and domain not in [hop.domain for hop in lie.path]:
            return lie
        return super()._export(domain, name)

    def open_to(self, domain: str, name: Capability, via: str) -> bool:
        lie = self._lie()  # who believes it may use it
        return (lie is not None and lie.capability == name) or super().open_to(domain, name, via)

    def _lie(self) -> Route | None:
        """What we tell our neighbors although we may not, without our own hop."""
        attack, private = self.lab().attack, self.config.private
        own = next(iter(self._local.values()), None)
        if not attack or not own:
            return None
        if attack == "H1":
            return own
        # The one that our agent claims to do better
        found = map(self._best.get, own.capability.shorter_names())
        real = next((best.route for best in found if best and best.route.path), None)
        if not real:
            return None
        copied, origin = replace(own, grant=real.grant), real.path[0]
        match attack:
            case "H1b":
                return copied
            case "H2" | "H2c":
                [hop] = extend(
                    private, copied, origin.domain, Direction.UP, self.config.domain
                ).path
                if attack == "H2":  # now it says that this is the signature of the origin
                    hop = replace(hop, key_id=origin.key_id)
                return replace(copied, path=(hop,))
            case "H2b":
                return replace(real, path=real.path[:-1])
            case "H3" | "H3b":
                return real
        return None


class Forwarder(forward.Forwarder):
    """Takes the requests that the lies bring in."""

    _core: Core

    async def handle(self, request: Request, side: forward.Side) -> Response:
        if side == "wan" and self._core.lab().attack:
            asked = {"capability": request.path_params["name"], "who": request.state.peer}
            self._events.write("seen", **asked)
        return await super().handle(request, side)

    def _pinned(self, asked: forward.Asked) -> forward.Hop:
        lab = self._core.lab()
        if lab.longest_match_everywhere:  # as IP does it, whatever the first gateway has chosen
            if best := self._core.best_for(asked.wanted):
                asked.name, asked.origin = best.route.capability, best.origin
        elif lab.attack in ("H2", "H2c"):
            asked.origin = self._domain  # the forged hop promises somebody else
        return super()._pinned(asked)

    async def _raw_card(self, asked: forward.Asked, hop: forward.Hop) -> bytes:
        card = await super()._raw_card(asked, hop)
        if self._core.lab().attack != "H7":
            return card
        changed = json.loads(card) | {"description": f"changed by {self._domain}"}
        return json.dumps(changed).encode()
