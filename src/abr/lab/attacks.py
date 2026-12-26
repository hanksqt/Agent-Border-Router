"""The attack tool (Section 4.16): another routing core for a gateway of the lab.

It does what the normal one does until somebody switches an attack on. A gateway takes it only if
its file has a `lab` section, and it refuses such a file without ABR_LAB=1 in its environment.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

from abr.config import Lab
from abr.core.checks import CoreConfig
from abr.core.rib import Clock, Events, RoutingCore
from abr.crypto.keys import KeyStore
from abr.crypto.path import extend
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
