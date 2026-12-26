# Interop

ABRP carries A2A requests and finds its neighbors through DNS-AID records. Two tools that know nothing about ABRP check that it does not break either standard:

```
make tools-coredns tools-tck
make check-p12
```

The check takes a bit over a minute. It uses the addresses of the local lab, so it stops that lab if it runs.

| Tool | Version | Alone |
|---|---|---|
| A2A conformance kit | commit `5e6f37c` | `make tck` |
| DNS-AID library | 0.28.1, commit `a4e6063` | `make interop-dns` |

Neither of them is in `pyproject.toml`. `make tools-tck` puts the kit into `vendor/a2a-tck` and gives it a Python 3.15 of its own in `vendor/tck-env`. `scripts/run-dns-aid.py` names its packages in its first lines, and `uv run` builds an environment for them.

## The conformance kit

The kit has an agent of its own that does whatever the id of a message says. `scripts/tck-agent.py` starts it with JSON-RPC only, and the kit runs twice:

1. Directly against the agent, on 127.0.0.1 port 9999.
2. Through ABRP. The same agent takes the place of agent-east in a local lab, and the session between noc and east is shut. So the kit talks to gw-noc, and every request passes gw-hub and gw-east before it reaches the agent.

The kit cannot show a client certificate. For this test gw-noc runs with the lab switch `plain_lan`, which means HTTP without TLS on its LAN side. A gateway refuses a file with this switch unless `ABR_LAB=1` is set. Between the gateways everything is as usual.

| | Passed | Failed | Skipped |
|---|---|---|---|
| Directly | 85 | 3 | 175 |
| Through three domains | 87 | 1 | 175 |

Every test that passes directly also passes through the gateways. That is what `tck.compare` checks, test by test.

ABRP does not make an agent better. The 2 extra passes are tests of the card's caching headers. The kit's agent sends none, and a gateway adds `Cache-Control` and `ETag` to every card it hands out.

CORE-SEND-003 fails both times. It wants an error for a file type that the agent does not support, and the kit's own agent accepts it.

126 of the skipped tests need gRPC or REST, and ABRP carries only JSON-RPC. 30 are about push notifications, which a gateway refuses. The other 19 have reasons of their own, for example that this agent has no extended card.

The kit found two mistakes in the gateway, both fixed in Phase 12:

- It adds a slash to the URL from the agent card. The gateway found no capability with that name and answered `NO_ROUTE`.
- Its tests of `ListTasks` send `context_id`. A2A wants `contextId`, but the SDK reads both, so the agent alone accepted it and the gateway refused it. Now a gateway takes both names too. If a request has both at once, it is still refused, because the gateway might check one id while the agent uses the other.

## The DNS-AID library

`scripts/run-dns-aid.py` asks the lab's CoreDNS for the agent `gw` of `east.example` with the protocol `a2a`. It has to print

```
gw a2a gw.east.example 8443
```

which is the address where gw-east takes requests of its neighbors. The library then tries to fetch the card behind the `well-known` parameter of the record. It cannot, because `gw.east.example` exists only in the lab's DNS.

## What this does not show

There is no second implementation of ABRP, so nobody has checked the protocol between gateways from the outside. `tests/golden/vectors.json` is there for whoever writes one, and `wireshark/abrp.lua` reads the wire format with separate code.
