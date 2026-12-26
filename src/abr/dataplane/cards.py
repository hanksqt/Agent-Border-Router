"""Agent cards: unchanged between gateways, and an edited copy for our own clients (3.22)."""

from __future__ import annotations

import json

from abr.dataplane.rpc import alike
from abr.names import Capability

PATH = "/.well-known/agent-card.json"

# Gone, because the content changed or because the client would call the agent directly. All but
# the first are from A2A 0.3, and SDKs still read them
_REMOVED = ("signatures", "url", "preferredTransport", "additionalInterfaces", "protocolVersion")


def parse(raw: bytes) -> dict[str, object]:
    """Raises ValueError if this is no card."""
    try:
        card = json.loads(raw)
    except RecursionError:
        raise ValueError("the card is nested too deeply") from None
    if not isinstance(card, dict):
        raise ValueError("a card is one object")
    return card


def client_card(raw: bytes, capability: Capability, base_url: str) -> bytes:
    """The same agent, reached through us. Raises ValueError if this is no card."""
    card = parse(raw)
    interface = {
        "url": f"{base_url}/cap/{capability}",
        "protocolBinding": "JSONRPC",
        "protocolVersion": "1.0",
    }
    can = card.get("capabilities")
    can = _without(can if isinstance(can, dict) else {}, ("pushNotifications", "extendedAgentCard"))
    card = _without(card, ("supportedInterfaces", "capabilities", *_REMOVED))
    card["supportedInterfaces"] = [interface]
    card["capabilities"] = can | {"pushNotifications": False, "extendedAgentCard": False}
    return json.dumps(card).encode()


def _without(fields: dict[str, object], names: tuple[str, ...]) -> dict[str, object]:
    """Also without names that A2A's parser takes for one of these."""
    return {key: fields[key] for key in fields if not any(alike(key, name) for name in names)}
