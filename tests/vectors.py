"""The test vectors of Section 3.27 as objects, for every test that needs a real route."""

import json
from hashlib import sha256
from pathlib import Path

from abr.crypto.grant import Grant, issue
from abr.crypto.keys import KeyStore, private_from_seed, public_bytes
from abr.names import Capability
from abr.wire.messages import Hop, Keepalive, Notification, Open, Origin, Role, Route, Update

DATA = json.loads((Path(__file__).parent / "golden/vectors.json").read_text())
OCTETS = {name: bytes.fromhex(entry["hex"]) for name, entry in DATA["messages"].items()}
PRIVATE = {n: private_from_seed(bytes.fromhex(key["seed"])) for n, key in DATA["keys"].items()}

NAMESPACE = "netops.example"
CHANGE = Capability.parse("netops.example/change.apply")
KEYS = KeyStore(
    domains={n: [public_bytes(key)] for n, key in PRIVATE.items() if n != NAMESPACE},
    anchors={NAMESPACE: [public_bytes(PRIVATE[NAMESPACE])]},
)
ORIGIN = Origin(
    issued=1_800_000_000_000, lifetime=60, flags=0, card_digest=sha256(b"card").digest()
)
GRANT = issue(
    PRIVATE[NAMESPACE],
    Grant(1, 1_799_990_000, 1_800_090_000, NAMESPACE, "change.apply", 1, "east.example"),
)


def _hop(domain, direction, number):
    key = bytes.fromhex(DATA["keys"][domain]["key_id"])
    return Hop(domain, direction, key, bytes.fromhex(DATA["intermediate"][f"signature_{number}"]))


EAST_HOP = _hop("east.example", 0, 1)  # to hub, its provider
HUB_HOP = _hop("hub.example", 2, 2)  # to noc, its customer
AT_HUB = Route(CHANGE, ORIGIN, (EAST_HOP,), GRANT)
AT_NOC = Route(CHANGE, ORIGIN, (EAST_HOP, HUB_HOP), GRANT)

MESSAGES = {
    "keepalive": Keepalive(),
    "end_of_rib": Update(),
    "open": Open(3, Role.CUSTOMER, bytes(range(8)), "east.example", "abr/0.1.0"),
    "notification": Notification(4, 0, "hold timer expired"),
    "withdraw": Update(withdrawn=(CHANGE,)),
    "update_hop_1": Update(route=AT_HUB),
    "update_hops_1_2": Update(route=AT_NOC),
}
