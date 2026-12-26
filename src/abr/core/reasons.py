"""Why a route is refused: the 20 codes of Section 3.13, in the order of the checks."""

from __future__ import annotations

from enum import StrEnum


class Reason(StrEnum):
    FIRST_HOP_MISMATCH = "first_hop_mismatch"
    LOOP = "loop"
    DUPLICATE_DOMAIN = "duplicate_domain"
    FROM_FUTURE = "from_future"
    EXPIRED = "expired"
    POLICY_DENIED = "policy_denied"
    GRANT_MALFORMED = "grant_malformed"
    GRANT_NAMESPACE = "grant_namespace"
    NO_TRUST_ANCHOR = "no_trust_anchor"
    GRANT_UNKNOWN_KEY = "grant_unknown_key"
    GRANT_BAD_SIGNATURE = "grant_bad_signature"
    GRANT_EXPIRED = "grant_expired"
    GRANT_CAPABILITY = "grant_capability"
    GRANT_TOO_SPECIFIC = "grant_too_specific"
    ORIGIN_MISMATCH = "origin_mismatch"
    NO_KEY = "no_key"
    UNKNOWN_KEY = "unknown_key"
    BAD_HOP_SIGNATURE = "bad_hop_signature"
    DIRECTION_MISMATCH = "direction_mismatch"
    ROUTE_LEAK = "route_leak"
