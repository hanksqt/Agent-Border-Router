# ABRP, version 1

ABRP, the Agent Border Routing Protocol, is a path vector protocol for the capabilities of AI agents. Gateways of different organizations tell each other what the agents behind them can do and over which domains a request gets there, and they pass A2A requests on along these routes. This is the protocol as `abr` 1.0.0 speaks it.

It is an experiment. It is no standard and has not been submitted to the IETF. The same text, written as an Internet-Draft, is in [draft/](../draft/). Unit tests compare the tables here with the code, and [tests/golden/vectors.json](../tests/golden/vectors.json) pins the wire format.

All numbers are in network byte order. MUST, SHOULD and MAY follow RFC 2119 and RFC 8174.

## 1. Terms

| Term | Meaning |
|---|---|
| Domain | An organization, named by a DNS name such as `east.example`. Plays the part of an autonomous system |
| Gateway | The border router of a domain. One per domain in version 1 |
| Neighbor | The domain at the other end of an ABRP session |
| Relationship | What a neighbor is to us: provider, customer or lateral peer |
| Capability | Something an agent can do, named `<namespace>/<name>` |
| Namespace | A DNS name whose holder decides who may offer the capabilities under it |
| Trust anchor | A namespace holder's public key, configured locally |
| Grant | A signed statement of a namespace holder: this domain may announce this capability |
| Route | An announcement that a capability can be reached, with its path and proof |
| Origin | The domain whose agent does the work. First domain in the path |
| First gateway | The gateway that receives the request from a client of its own domain |
| Transit gateway | A gateway that forwards for others |
| Origin gateway | The gateway that hands the request to the agent |
| Follow-up | A request that names an existing task or context |

## 2. Names

```
capability = namespace "/" name
namespace  = domain
domain     = label 1*( "." label )
name       = label 0*7( "." label )
label      = alnum [ *61( alnum / "-" ) alnum ]
alnum      = %x61-7A / DIGIT                      ; a to z in lower case, 0 to 9
```

1. A domain has at most 253 octets, a capability at most 255. Names are compared octet by octet. Upper case is not allowed, so there is nothing to normalize.
2. A capability A **covers** B when both have the same namespace and A's labels are the first labels of B's name.

| A | B | A covers B? |
|---|---|---|
| `netops.example/change.apply` | `netops.example/change.apply` | Yes |
| `netops.example/change.apply` | `netops.example/change.apply.srlinux` | Yes |
| `netops.example/change.apply` | `netops.example/change.applyall` | No, labels are compared whole |
| `netops.example/change.apply` | `secops.example/change.apply` | No, different namespace |

3. A route for A means: the origin accepts requests for every capability that A covers.

## 3. Transport and session setup

1. ABRP runs over TCP. The port comes from DNS (Section 23). The default is 61179, which lies outside Linux's default range for outgoing ports (32768 to 60999).
2. TLS 1.3 is required, both sides present a certificate, and the ALPN name is `abrp/1`. Each side MUST check that this name was really selected and close the connection if not. 0-RTT MUST NOT be used.
3. The certificate of a gateway MUST contain the DNS name `gw.<domain>` as subject alternative name. The common name is ignored.
4. The domain whose name sorts first, octet by octet, dials. The other one listens and refuses connections from domains that should not dial, so two connections can never cross.
5. A listener accepts only configured neighbors. Any other certificate is closed without an ABRP message.
6. There is at most one session between two domains. If a new connection from the same neighbor passes all checks above, it replaces the old one, because the old one may be half open.
7. Both sides send OPEN at once. A side counts the session as set up only after it has received a valid OPEN and a KEEPALIVE.

## 4. Message header

Every message starts with 8 octets.

```
  0                   1                   2                   3
  0 1 2 3 4 5 6 7 8 9 0 1 2 3 4 5 6 7 8 9 0 1 2 3 4 5 6 7 8 9 0 1
 +-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+
 |        Magic (0x4142)         |  Version (1)  |     Type      |
 +-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+
 |            Length             |           Reserved            |
 +-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+
```

| Field | Octets | Value |
|---|---|---|
| Magic | 2 | 0x4142, the letters AB |
| Version | 1 | 1 |
| Type | 1 | 1 OPEN, 2 UPDATE, 3 NOTIFICATION, 4 KEEPALIVE (BGP's numbers) |
| Length | 2 | Whole message including the header, 8 to 16384 |
| Reserved | 2 | 0 when sent, ignored when received |

## 5. OPEN

| Field | Octets | Value |
|---|---|---|
| Hold Time | 2 | Seconds, at least 3. Zero is not allowed |
| Role | 1 | What the sender is to the receiver: 0 provider, 3 customer, 4 lateral peer (numbers from RFC 9234) |
| Reserved | 1 | 0 when sent, ignored when received |
| Boot ID | 8 | Random at process start. Lets an operator see whether a neighbor restarted or only the link flapped |
| Domain | 1 + n | Length, then the sender's domain name in ASCII |
| Parameters Length | 2 | Total length of the parameters |
| Parameters | n | Any number of: type (1), length (1), value |

Parameter type 1 is the software name and version, for display only. Unknown parameters MUST be ignored.

Checks on a received OPEN, in this order:

1. It parses. Otherwise NOTIFICATION 2/1.
2. The domain equals the one in the TLS certificate and the configured neighbor. Otherwise 2/2.
3. The roles fit: provider with customer, or lateral peer with lateral peer. Otherwise 2/11.
4. The hold time is 3 or more. Otherwise 2/6.

Both sides then use the lower of the two hold times.

## 6. UPDATE

An UPDATE withdraws any number of capabilities and announces at most one route.

| Field | Octets | Value |
|---|---|---|
| Withdrawn Length | 2 | Total length of the withdrawn list |
| Withdrawn | n | Any number of: length (1), capability |
| Capability Length | 1 | 0 when nothing is announced |
| Capability | n | The announced capability |
| Attributes | rest | Only when a capability is announced |

Each attribute:

| Field | Octets | Value |
|---|---|---|
| Flags | 1 | 0x80 critical. Other bits 0 when sent, ignored when received |
| Type | 1 | 1 ORIGIN, 2 PATH, 3 GRANT |
| Length | 2 | Length of the value |
| Value | n | |

1. ORIGIN, PATH and GRANT are critical and MUST each appear exactly once.
2. An unknown critical attribute makes the route unusable (Section 18). An unknown attribute without the critical flag MUST be ignored and MUST NOT be passed on, because no signature covers it.
3. There is no next hop attribute. The next hop is always the neighbor that sent the route.
4. An UPDATE with no withdrawn capability and no announced one is **End-of-RIB**: the sender's first full table is complete.

**ORIGIN** (44 octets) is written by the origin and never changes on the way.

| Field | Octets | Value |
|---|---|---|
| Issued | 8 | Milliseconds since 1970 |
| Lifetime | 2 | Seconds, 10 to 3600 |
| Flags | 1 | 0x01 safe: requests for this capability only read, so asking twice does no harm. Other bits 0 when sent, ignored when received, but covered by the signatures |
| Reserved | 1 | 0 when sent, ignored when received |
| Card Digest | 32 | SHA-256 of the agent card exactly as the agent serves it |

**PATH** lists the domains in the order the route traveled, origin first.

| Field | Octets | Value |
|---|---|---|
| Hop Count | 1 | 1 to 16 |
| then per hop: | | |
| Domain | 1 + n | Length, then the domain that sent the route on |
| Direction | 1 | Where this hop sent it: 0 up to its provider, 1 sideways to a lateral peer, 2 down to its customer |
| Key ID | 8 | First 8 octets of SHA-256 over the hop's raw public key |
| Signature | 64 | Ed25519 (Section 9) |

**GRANT** is a copy of the grant that allows the origin to announce this capability (Section 10).

## 7. NOTIFICATION

Fields: Code (1), Subcode (1), Text (up to 200 octets of UTF-8, for logs only). The sender closes the connection after it. Numbers follow BGP where a matching one exists.

| Code | Subcode | Meaning |
|---|---|---|
| 1 | 1 | Header: bad magic |
| 1 | 2 | Header: unsupported version |
| 1 | 3 | Header: bad length |
| 1 | 4 | Header: unknown type |
| 2 | 1 | OPEN: malformed |
| 2 | 2 | OPEN: the domain does not match the certificate or the configuration |
| 2 | 6 | OPEN: the hold time is too low |
| 2 | 11 | OPEN: the roles do not fit |
| 3 | 1 | UPDATE: it cannot be split into fields |
| 4 | 0 | Timer: the hold timer or the open timer ran out |
| 5 | 1 | State: OPEN expected |
| 5 | 2 | State: KEEPALIVE expected |
| 5 | 3 | State: OPEN in an established session |
| 6 | 1 | Cease: too many routes |
| 6 | 2 | Cease: shut down by the operator |
| 6 | 7 | Cease: replaced by a newer connection |

## 8. KEEPALIVE

A header with type 4 and nothing else, 8 octets. It is due when a third of the hold time has passed **since the last message this side sent**, whatever that message was.

## 9. Signatures on the path

All signatures are Ed25519 (RFC 8032). `lp8(x)` is one length octet followed by x. `||` joins octets. Texts in quotes are ASCII, and `\0` is one zero octet.

```
base  = SHA-256( "ABRP-ROUTE-V1\0" || lp8(capability) || ORIGIN value || SHA-256(GRANT value) )

T(1)  = SHA-256( "ABRP-HOP-V1\0" || base   || lp8(domain 1) || direction 1 || lp8(target 1) || key id 1 )
T(i)  = SHA-256( "ABRP-HOP-V1\0" || T(i-1) || lp8(domain i) || direction i || lp8(target i) || key id i || signature i-1 )

signature i = Ed25519( signing key of domain i, T(i) )
```

1. The target of hop i is the domain of hop i+1. For the last hop it is the receiver itself. It is not sent, so a route shown to anyone else does not verify.
2. A receiver MUST compute the whole chain with its own domain as the last target.
3. Because each signature covers the one before it, the capability, the origin fields, the grant, every domain, every direction and the order are all fixed.

## 10. Grants and trust anchors

A grant is a self contained binary object.

| Field | Octets | Value |
|---|---|---|
| Version | 1 | 1 |
| Algorithm | 1 | 1, Ed25519 |
| Key ID | 8 | Key of the namespace holder |
| Serial | 8 | Chosen by the holder, unique per namespace |
| Not Before | 8 | Seconds since 1970 |
| Not After | 8 | Seconds since 1970 |
| Namespace | 1 + n | |
| Prefix | 1 + n | The name part that is granted, such as `change.apply`. Length 0 grants the whole namespace |
| Max Extra Labels | 1 | How many labels the announced name may have beyond the prefix |
| Origin | 1 + n | The domain that may announce |
| Signature | 64 | Ed25519 over `"ABRP-GRANT-V1\0"` and all fields above |

1. Every gateway has two local lists: trust anchors (namespace to public keys) and domain keys (domain to public keys). Each entry may hold two keys, so a key can be replaced without a gap. The key ID says which one was used.
2. Holders SHOULD set Max Extra Labels to 0. A higher value lets a forged origin use the more specific names that nobody announces (RFC 9319 explains the same problem for maxLength). The lab uses 1 for `change.apply` to show it.
3. There is no revocation list. Grants SHOULD be short lived, 24 hours in the lab. A grant that has run out is noticed at the latest at the next refresh of the route.

## 11. Session state machine

```
              dial timer                 TLS up, ALPN ok              valid OPEN                KEEPALIVE
   +------+ ------------> +---------+ ------------------> +-----------+ --------> +--------------+ --------> +-------------+
   | IDLE |               | CONNECT |                     | OPEN_SENT |           | OPEN_CONFIRM |           | ESTABLISHED |
   +------+ <------------ +---------+                     +-----------+           +--------------+           +-------------+
      ^  |     failure                                      ^   |                        |                          |
      |  +--------- connection accepted (listener) ---------+   |                        |                          |
      +---------------------------------------------------------+------------------------+--------------------------+
                                       any error, NOTIFICATION, timer or closed connection
```

| ID | State | Event | Action | Next state |
|---|---|---|---|---|
| T1 | IDLE | Dial timer fires and this side dials | Find the neighbor (Section 23), open TCP and TLS, start the connect timer | CONNECT |
| T2 | IDLE | Connection from a neighbor that should dial, all checks of Section 3 pass | Send OPEN, start the open timer | OPEN_SENT |
| T3 | IDLE | Connection from an unknown domain, or from one that should not dial | Close without a message | IDLE |
| T4 | CONNECT | TLS is up and all checks of Section 3 pass | Send OPEN, start the open timer | OPEN_SENT |
| T5 | CONNECT | Refused, timed out, wrong certificate or wrong ALPN | Raise the backoff, start the dial timer | IDLE |
| T6 | OPEN_SENT | OPEN that passes all checks of Section 5 | Settle the hold time, send KEEPALIVE, start the hold timer | OPEN_CONFIRM |
| T7 | OPEN_SENT | OPEN that fails a check | Send NOTIFICATION 2/x, close | IDLE |
| T8 | OPEN_SENT | UPDATE or KEEPALIVE | Send 5/1, close | IDLE |
| T9 | OPEN_SENT | Open timer fires | Send 4/0, close | IDLE |
| T10 | OPEN_CONFIRM | KEEPALIVE | Start with empty tables for this neighbor, queue every best route, then End-of-RIB | ESTABLISHED |
| T11 | OPEN_CONFIRM | OPEN or UPDATE | Send 5/2, close | IDLE |
| T12 | ESTABLISHED | UPDATE | Restart the hold timer, hand it to the routing core | ESTABLISHED |
| T13 | ESTABLISHED | KEEPALIVE | Restart the hold timer | ESTABLISHED |
| T14 | ESTABLISHED | KEEPALIVE is due (Section 8) | Send it | ESTABLISHED |
| T15 | ESTABLISHED | OPEN | Send 5/3, close | IDLE |
| T16 | ESTABLISHED | More routes than `max_routes` | Send 6/1, close, stay down for 60 s | IDLE |
| T17 | OPEN_CONFIRM, ESTABLISHED | Hold timer fires | Send 4/0, reset the connection | IDLE |
| T18 | ESTABLISHED | A write is stuck for the send hold time | Reset the connection without a message | IDLE |
| T19 | OPEN_SENT, OPEN_CONFIRM, ESTABLISHED | NOTIFICATION received | Log it, close | IDLE |
| T20 | OPEN_SENT, OPEN_CONFIRM, ESTABLISHED | Bad header, or an UPDATE that cannot be split into fields | Send 1/x or 3/1, close | IDLE |
| T21 | OPEN_SENT, OPEN_CONFIRM, ESTABLISHED | Connection closed or reset | None | IDLE |
| T22 | Any | Operator shuts the neighbor down | Send 6/2 if connected, close, do not dial and do not accept | IDLE |
| T23 | OPEN_SENT, OPEN_CONFIRM, ESTABLISHED | A new connection from the same neighbor passes all checks of Section 3 | Send 6/7 on the old one and close it, send OPEN on the new one | OPEN_SENT |

Leaving ESTABLISHED always does three things, in this order: drop everything this neighbor announced and everything we announced to it, choose new best routes for the capabilities concerned, and end every request that is waiting for an answer from this neighbor with `OUTCOME_UNKNOWN`.

## 12. Timers and limits

| Name | Value | Notes |
|---|---|---|
| Connect timer | 2 s | TCP and TLS handshake together |
| Open timer | 5 s | Waiting for the neighbor's OPEN |
| Hold time | 3 s offered | The lower offer wins, never below 3 s |
| Keepalive | hold time / 3 | Since the last message sent |
| Send hold time | 2 x hold time | A write that makes no progress (RFC 9687) |
| DNS lookup | 2 s | The question goes out again after 0.5 s, because packets get lost |
| Dial backoff | 0.2 s, doubling up to 5 s | Times a random factor of 0.75 to 1. Back to 0.2 s after a session that lasted 10 s |
| Route lifetime | 60 s | Set by the origin |
| Route refresh | lifetime / 3 | The origin signs a new Issued time |
| Sweep | 1 s | Drops expired routes, ends blocks |
| Clock difference allowed | 5 s | For routes from the future, and in the waiting time after an unknown outcome |
| Next hop block | 5 s | After a failed connection on the data plane |
| Routes per neighbor | 1000 | `max_routes` in the configuration |
| Hops | 16 | In PATH and in `ABRP-Via` |
| Agent probe | every 1 s, timeout 1 s | 3 failures in a row mean down, 3 successes mean up again, 1 success at first start |
| Request to next hop | connect 1 s, read 60 s, write 5 s | Connect includes the TLS handshake. Work that takes longer: Section 20 |
| Start limit of a request | 10 s | From the moment the first gateway receives it |
| Retry waits | 50, 100, 200 ms | First gateway only |
| HTTP connections kept open | server 75 s, client 20 s | The client MUST be the shorter one, or its next request can meet a connection that the server is just closing |
| Request body | 1 MiB | HTTP 413 above that |
| Answer body | 10 MiB | More than that ends as `OUTCOME_UNKNOWN`. Streams have no limit |
| Remembered tasks and contexts | 10,000 per gateway | In a file that is read again at the start. Oldest go first |
| Task and context ids | 256 characters | A longer one in a request gets -32602, in an answer it is not remembered |

## 13. Checks on a received route

The checks run in this order, cheap ones first, and stop at the first failure. A refused route stays in Adj-RIB-In with its reason code, is never used, and is judged again when keys, policy or mode change.

| # | Reason code | The route is refused when |
|---|---|---|
| 1 | `first_hop_mismatch` | The last domain in PATH is not the neighbor that sent it |
| 2 | `loop` | Our own domain is in PATH |
| 3 | `duplicate_domain` | A domain appears twice |
| 4 | `from_future` | Issued is more than 5 s ahead |
| 5 | `expired` | Issued plus Lifetime is in the past |
| 6 | `policy_denied` | No entry of this neighbor's import list covers the capability |
| 7 | `grant_malformed` | The grant does not parse, or its version or algorithm is unknown |
| 8 | `grant_namespace` | The grant is for another namespace |
| 9 | `no_trust_anchor` | We have no key for this namespace |
| 10 | `grant_unknown_key` | The key ID is not one of the namespace's keys |
| 11 | `grant_bad_signature` | The signature does not verify |
| 12 | `grant_expired` | Now is outside Not Before and Not After |
| 13 | `grant_capability` | The capability does not start with the granted prefix |
| 14 | `grant_too_specific` | It has more extra labels than allowed |
| 15 | `origin_mismatch` | The first domain in PATH is not the one the grant names |
| 16 | `no_key` | We have no key for a domain in PATH |
| 17 | `unknown_key` | The key ID of a hop is not one of that domain's keys |
| 18 | `bad_hop_signature` | A hop signature does not verify |
| 19 | `direction_mismatch` | The last hop's direction does not fit our relationship: a customer sends up, a lateral peer sideways, a provider down |
| 20 | `route_leak` | The directions are not: any number of 0, then at most one 1, then any number of 2 |

Codes 16, 17 and 18 name the domain in the event log.

A gateway MUST run all checks. The lab adds a switch for experiments: mode `off` skips checks 7 to 18, mode `origin` skips 16 to 18, mode `path` runs everything, and `leak_check` turns 19 and 20 on or off. The leak check is only worth something in mode `path`, because unsigned directions can be invented.

## 14. Choosing the best route

For each capability name, among all routes that passed the checks and whose neighbor is not blocked:

1. Highest preference: local agent 1000, from a customer 300, from a lateral peer 200, from a provider 100. An operator MAY add 0 to 99 per neighbor (`prefer`), which can never lift a route into the next band.
2. Shortest PATH.
3. Lowest neighbor domain name, octet by octet.

There is exactly one best route per name. The same input always gives the same result, on every run.

## 15. Export rules

A gateway announces its best route for a name to a neighbor only if all of these hold:

1. The neighbor's domain is not in the path.
2. The table allows it:

| Best route came from | To a customer | To a lateral peer | To a provider |
|---|---|---|---|
| A local agent | yes | yes | yes |
| A customer | yes | yes | yes |
| A lateral peer | yes | no | no |
| A provider | yes | no | no |

3. An entry of this neighbor's export list covers the capability. No list means nothing is announced (RFC 8212).

Before sending, the gateway appends its own hop: its domain, the direction for this neighbor, its key ID and its signature.

A list entry is `*` for everything, `netops.example/` for a namespace, or `netops.example/change.apply` for that name and everything it covers.

## 16. Life of a route

1. **Start.** An agent becomes healthy. The origin gateway signs an ORIGIN and announces the route.
2. **Refresh.** Every 20 s the origin signs a new Issued time. The new route replaces the old one everywhere. Only the origin can extend a route's life.
3. **Change.** A new agent card gives a new digest and an immediate new announcement.
4. **Withdraw.** Sent at once when the best route is gone or may no longer be exported.
5. **Expire.** A route whose lifetime ran out is dropped even if nobody withdrew it. This is what limits a transit that hides a withdrawal.
6. **Block.** If a connection to a next hop fails on the data plane, all routes through that neighbor are out of the choice for 5 s, and neighbors are told about the new best route. This reacts faster than the hold timer.
7. **Drain.** The operator withdraws a local capability while the agent keeps running. Requests that still arrive for it are served.

## 17. Sending updates

A sender does not queue messages. For each neighbor it keeps a list of capabilities that need another look, in order and without duplicates. When the connection can take data, it takes the next name, works out what the neighbor should know now, compares that with what it sent last, and sends an announcement, a withdrawal or nothing. If a route changes ten times while the connection is busy, the neighbor sees only the last state. The TLA+ model sends in exactly this way.

## 18. Error handling

| What is wrong | Reaction |
|---|---|
| Header, or an UPDATE that cannot be split into withdrawn list and capability | NOTIFICATION, connection closed |
| Attribute missing, twice, too short, too long, unknown and critical, hop count or lifetime or direction out of range | Treat as withdraw (RFC 7606): the capability's old route from this neighbor is removed, the session stays up |
| A capability or domain that breaks the grammar of Section 2 | The route is not used and logged as `bad_name`. If the capability itself is fine, its old route from this neighbor is removed. The session stays up |
| Any check of Section 13 fails | The route is kept but not used |

## 19. Forwarding A2A requests

| Listener | URL | Who may call |
|---|---|---|
| LAN, HTTPS 8443 | `https://gw.<domain>:8443/cap/<namespace>/<name>` | Clients with a certificate `*.<own domain>` |
| WAN, HTTPS 8443 | `https://gw.<domain>:8443/fwd/<namespace>/<name>` | Configured neighbors, certificate `gw.<neighbor>` |

`/.well-known/agent-card.json` below either URL returns the card. `GET /catalog` on the LAN side lists the names that have a valid route now, with their safe flag. A slash at the end of a URL does not matter, because some A2A clients add one.

Which route a request uses:

1. **First gateway, new request:** the best route of the longest announced name that covers the requested one. It writes the announced name into the `/fwd/` URL and the route's origin into `ABRP-Origin`.
2. **Every later gateway:** the best route of exactly the name in the URL that starts at exactly this origin. No second longest match and no other provider, because the first gateway has already written down who does the work. If there is no such route, the answer is `NO_ROUTE` and the first gateway chooses again.
3. **Follow-up:** Section 21.
4. **For a neighbor,** a gateway uses only routes that it may announce to that neighbor (rules 2 and 3 of Section 15). For all others the answer is `NO_ROUTE`. So an export list also says who may use a capability.

Headers between gateways:

| Header | Meaning |
|---|---|
| `ABRP-Via` | Domains the request has passed, in order, each gateway adds its own at the end |
| `ABRP-Requested` | The capability the client asked for, which can be more specific than the announced name |
| `ABRP-Origin` | The domain whose agent has to answer |
| `ABRP-Start-By` | Milliseconds since 1970. No gateway may send the request on after this time. Set by the first gateway |
| `ABRP-Served-By` | On the answer: the domain whose agent answered |

1. A gateway MUST remove every `ABRP-` header that comes from a client, with one exception: a client MAY send `ABRP-Start-By` itself. The first gateway then uses the earlier time of the two, so a client can only shorten the limit.
2. On the WAN side the last entry of `ABRP-Via` MUST be the domain in the caller's certificate, otherwise `NOT_PERMITTED`.
3. A gateway that finds itself in `ABRP-Via`, or finds 16 entries, answers `LOOP_DETECTED`. This is the same idea as CDN-Loop (RFC 8586).
4. Right before a gateway sends a request on, to another gateway or to an agent, it compares `ABRP-Start-By` with its own clock. If the time has passed, it answers `TOO_LATE` and does nothing else.
5. Only these request headers are passed on: `Content-Type`, `Accept`, `A2A-Version`, `A2A-Extensions`, `traceparent`. Credentials of the client never leave its domain. Of the answer's headers these come back: `Content-Type`, `Cache-Control`, `A2A-Extensions`, `ABRP-Served-By`.
6. The first gateway accepts only `SendMessage`, `SendStreamingMessage`, `GetTask`, `ListTasks`, `CancelTask` and `SubscribeToTask`. Methods about push notification configs get -32003, `GetExtendedAgentCard` gets -32004, everything else gets -32601.
7. The JSON-RPC body is passed on byte for byte. Streams are passed on as they arrive.
8. A gateway and an agent read the same octets with two different parsers, and both have to see the same task. So a gateway takes the fields it needs under their name in JSON or in A2A's proto file (`contextId`, `context_id`), as the SDK does. Two names of one field, a name that appears twice, and a name that only looks like one of these (`taskID`) get an error.

## 20. Failures, retries and error codes

| What happened | Was it done? | First gateway | Client sees in the end |
|---|---|---|---|
| No route | No | Waits 50, 100, 200 ms and looks again | The answer, or `NO_ROUTE` |
| Connection to the next hop fails or its TLS handshake takes over 1 s | No | Blocks that neighbor for 5 s and tries the next best route | The answer, or `NEXT_HOP_UNREACHABLE` |
| The next gateway answers `NO_ROUTE`, `NEXT_HOP_UNREACHABLE` or `LOOP_DETECTED` | No | Tries again | The answer, or that error |
| The request was sent, then the connection broke, the read timer ran out, or the target was declared down | Unknown | Safe capability: tries again. Otherwise stops | The answer, or `OUTCOME_UNKNOWN` |
| The next gateway answers `OUTCOME_UNKNOWN` | Unknown | Same as above | Same as above |
| A gateway finds that the start limit has passed | No | Stops | `TOO_LATE`, if anybody is still waiting |
| The agent answers, with a result or with its own error | Yes | Passes it on | The agent's answer |

1. The first gateway makes at most four attempts for one request. Transit and origin gateways never retry. If they did, delays and duplicates would multiply at every hop.
2. A stream that breaks after its first event ends with one last event that carries `OUTCOME_UNKNOWN`. It is never retried, not even for a safe capability, because the client already has part of an answer.
3. When an agent is declared down or a session ends, requests that wait for it end at once and do not wait for the read timer.
4. An error with `ABRP-Served-By` is the agent's own, whatever its code. The agent has done something, so nobody tries again. Without that header the error comes from the next gateway.
5. Once an attempt has ended as unknown, only an answer of an agent changes that. If the next attempt ends with `NO_ROUTE`, the client still gets `OUTCOME_UNKNOWN`, because the first one may have been done.

Errors are JSON-RPC errors with HTTP status 200. Each carries a `google.rpc.ErrorInfo` detail with domain `abrp`, the name below as reason, and metadata (capability, gateway, and what was tried).

| Code | Name | Meaning |
|---|---|---|
| -31501 | `NO_ROUTE` | No valid route covers this capability. Nothing was done |
| -31502 | `NEXT_HOP_UNREACHABLE` | The next gateway or agent refused the connection. Nothing was done |
| -31503 | `OUTCOME_UNKNOWN` | The request was sent and no answer came. Check before sending it again |
| -31504 | `TASK_OWNER_UNREACHABLE` | The domain that owns this task cannot be reached. The task is not moved to anyone else |
| -31505 | `LOOP_DETECTED` | The request came back to a gateway it had passed |
| -31506 | `NOT_PERMITTED` | The caller is not a neighbor, not a client of this domain, or lies about where it comes from |
| -31507 | `TOO_LATE` | The request reached a gateway after its start limit. Nothing was done |

These codes lie outside the ranges reserved by JSON-RPC (-32768 to -32000) and used by A2A.

**After `OUTCOME_UNKNOWN`.** A client SHOULD put a context id of its own (a UUID) into every request that changes something. Then it can find out what happened:

1. Wait until 15 s after the request was sent. That is the start limit plus the allowed clock difference, so from now on no gateway can start it any more.
2. Call `ListTasks` with that context id. It goes to the domain that got the request (Section 21).
3. The task is listed. Its state is the answer.
4. The list is empty. Ask again after 5 s, because an agent that was frozen may still have the request in a buffer. A second empty list means it was never done, and sending it again is safe.
5. `TASK_OWNER_UNREACHABLE` means still unknown. Ask later, or tell a person.

**What this needs from agents.** Step 4 trusts the memory of the agent. An agent that offers something that is not safe MUST know a task before it starts to work on it, and MUST still know it after a crash. Otherwise it answers with an empty list after a restart, although it may have done the work, and the client does it again. An agent that drops old tasks MUST answer an unknown context id with an error from then on, for the same reason as a gateway (Section 21, rule 8). The lab agent keeps its newest 10,000 tasks in a file. After a crash it lists those it was working on as failed, and then a person has to look.

The same steps work when the client's connection to its own gateway broke. For that case the client should send `ABRP-Start-By` itself, because a frozen first gateway has not set one yet.

**Long work.** A request that waits for its result ends as `OUTCOME_UNKNOWN` after 60 s of silence. For longer work the client sets `return_immediately` in A2A's `SendMessageConfiguration`, gets the task id at once and asks with `GetTask`, or it uses a stream. This also shortens the time in which an outcome can become unknown from the whole task to a few milliseconds.

## 21. Follow-ups to a task

1. The first gateway remembers for each task id and context id it sees in an answer: which client asked, which domain is the origin, and under which announced name. A context id that the client chose itself is remembered **before** the request is sent on. If another attempt goes to another origin, the new origin replaces the old one. If the request was certainly not done, the entry is removed again.
2. The origin gateway remembers in the same way which domain asked (the first entry of `ABRP-Via`).
3. Transit gateways remember nothing.
4. For a follow-up, the first gateway takes `ABRP-Origin` from its memory and uses the best route **that starts at that origin**, even if another provider's route is better now.
5. If no route to the origin is left after the waits of Section 20, the answer is `TASK_OWNER_UNREACHABLE`. **Known limit:** this also happens when the owner lives but no neighbor tells about it any more, because a gateway announces only its best route for a name. Example: a task runs at west, east comes back, and gw-hub announces only east again. BGP has the same gap and closes it with ADD-PATH (RFC 7911). `abr` does not have it.
6. At the first and at the origin gateway, a task id that is unknown or belongs to another client or domain gets A2A's own error -32001 (task not found) with the reason `TASK_NOT_FOUND`. The two cases look the same on purpose.
7. An unknown context id is allowed in a new message, because A2A lets clients choose one. A known one that belongs to somebody else gets -32001.
8. `ListTasks` goes to the current best route, or to the owner of the given context id. The first and the origin gateway remove every task whose id and context both do not belong to the caller, lower `totalSize` accordingly, and remember the ids of the rest. Once the memory has had to drop its oldest ids, `ListTasks` with an unknown context id gets -32001 as well, because an empty list would say that nothing was done.
9. This memory is a file with one line per entry, so it survives a restart of the gateway. If the entry for a context id cannot be written before sending, the gateway answers -32603 and does not send the request. Otherwise an empty list could later mean "done, but forgotten". If an id learned from an answer cannot be written, the gateway logs `owner_file_failed` and still passes the answer on.

## 22. Agent cards

1. The origin gateway fetches the card with every probe and puts the SHA-256 of the raw bytes into ORIGIN.
2. `/fwd/.../.well-known/agent-card.json` takes the same `ABRP-` headers as a request and returns the raw bytes unchanged at every hop.
3. The first gateway compares the digest with the signed one. If they differ, it asks again after 100 ms, up to three times, because the agent may just have changed its card. Then it answers HTTP 502 with `CARD_DIGEST_MISMATCH`. No route gives HTTP 404, an unreachable next hop 502, a caller that may not ask 403, bad headers 400, a loop 508.
4. For its client, the first gateway then edits a copy: `supportedInterfaces` becomes one JSONRPC 1.0 entry with its own LAN URL, the fields in which A2A 0.3 kept the agent's address are removed, `signatures` is removed because the content changed, `pushNotifications` and `extendedAgentCard` become false. It adds `Cache-Control: max-age=5` and an `ETag`.

## 23. Finding a neighbor through DNS

For neighbor `east.example`, ask for the SVCB records of `gw.east.example`:

```
gw.east.example. 60 IN SVCB 1 . alpn="abrp/1"   port=61179 ipv4hint=203.0.113.6 key65402="abrp"
gw.east.example. 60 IN SVCB 2 . alpn="http/1.1" port=8443  ipv4hint=203.0.113.6 key65402="a2a" key65409="agent-card.json"
```

1. The record with `key65402="abrp"` gives address and port of the session, the one with `"a2a"` those of the WAN listener. Both are needed. Of several records for the same protocol the one with the lowest priority counts.
2. A record is ignored if its `alpn` does not contain `abrp/1` or `http/1.1`, if port or `ipv4hint` is missing, or if it lists a `mandatory` parameter that is not one of these (RFC 9460, Section 8).
3. Key 65402 is the DNS-AID library's `bap` parameter. The DAWN draft calls it `proto` and has no number for it yet. It lies in the private range, so the number is configurable. Key 65409 is `well-known`. It is there for DNS-AID clients, a gateway does not read it.
4. Look the records up before every dial, and again for the requests when the TTL has passed, after 60 s at the latest. The gateway that is dialed needs that too: it never dials, but it sends requests to the other side.
5. If a lookup fails, use the last known answer. A request never waits for DNS, except the first one if nothing is known yet.
6. A configured address (`address:`) replaces the lookup.

## 24. Security considerations

| Threat | What ABRP does | What remains |
|---|---|---|
| A domain announces a capability it was not granted | Grants, checks 7 to 15 | Whoever holds the namespace key decides |
| It announces a more specific name | Max Extra Labels, check 14 | A generous value plus mode `origin` is still open. Mode `path` closes it |
| Forged, shortened or changed path | Checks 16 to 18 | None known |
| Route leak | Signed directions, checks 19 and 20 | Two neighboring domains that lie together can still hide a leak |
| Old route sent again after a withdrawal | Lifetime | Up to 60 s |
| Transit hides a withdrawal | Lifetime, signed by the origin | Up to 60 s. Requests fail with `NO_ROUTE` or go through another route in that time |
| Forged DNS answer | TLS names | No session with that neighbor, which is a denial of service |
| Flood of routes | `max_routes`, cheap checks first, one event loop turn after each update | One neighbor can still use a lot of CPU below that limit. There is no rate limit |
| A neighbor guesses the name of a capability nobody announced to it | The export rules hold for requests too (Section 19) | None known |
| A client or domain asks for somebody else's task | Section 21, fail closed. Agents accept only the certificate of their own gateway | A transit knows the ids of tasks that pass through it |
| Loops on the data plane while routes change | `ABRP-Via` | None known |
| Request executed twice, or long after the client gave up | Retry rule, start limit, asking by context id (Section 20) | A client that sends again without asking. An agent that was frozen itself can start what it had already received. An agent that forgets its tasks in a crash |
| Transit gateway reads requests | Nothing | **Open.** Transits see plaintext, like a TLS terminating proxy. Choose who your providers are |
| Transit gateway changes requests or invents the asking domain | Nothing | **Open.** Requests signed end to end (RFC 9421) would close it |
| Capability names as prompt injection | `abr noc ticket` shows a model only the names and texts that the NOC wrote into its own catalog (`lab/catalog.yaml`) | None known |
| Stolen signing key | Two keys per domain allow a quick change | Until every other domain has removed the old key, the thief can sign |
| Transit that does not validate | Forwarding by exact name | It can still lose or read the traffic |

## 25. Operational considerations

1. Drain before stopping an agent or a gateway. Without it, requests in flight end as `OUTCOME_UNKNOWN`: request rate times task duration of them.
2. Replace a signing key in three steps: add the new public key at every domain, switch the private key, remove the old public key.
3. Alert on refused routes. `route_leak`, `origin_mismatch` and `bad_hop_signature` should never happen by accident in a healthy network.
4. Keep clocks within 5 s of each other (NTP). Route lifetimes, grants and start limits compare times of different machines.
5. The hold time of 3 s assumes gateways that are not starved of CPU. On busy machines raise it on both sides.
6. The graph of provider relationships must have no circle: nobody may be a provider of its own provider, also not over several steps. Otherwise the routes may never settle, as in BGP.

## 26. IANA considerations

None requested. Port 61179 lies in the dynamic range, the ALPN name `abrp/1` and the SVCB keys are private use for experiments. If the draft ever moves forward, it needs a port, an ALPN name and registries for message types, attribute types, codes and algorithms.

## 27. Test vectors

These values pin the wire format. They are also in [tests/golden/vectors.json](../tests/golden/vectors.json).

Private Ed25519 seeds are 32 equal octets: east 0x01, west 0x02, hub 0x03, noc 0x04, rogue 0x05, namespace `netops.example` 0x11.

| Key | Public key | Key ID |
|---|---|---|
| east.example | `8a88e3dd7409f195fd52db2d3cba5d72ca6709bf1d94121bf3748801b40f6f5c` | `34750f98bd59fcfc` |
| west.example | `8139770ea87d175f56a35466c34c7ecccb8d8a91b4ee37a25df60f5b8fc9b394` | `6a3803d5f059902a` |
| hub.example | `ed4928c628d1c2c6eae90338905995612959273a5c63f93636c14614ac8737d1` | `b62e867fa2f33afe` |
| noc.example | `ca93ac1705187071d67b83c7ff0efe8108e8ec4530575d7726879333dbdabe7c` | `c5b940ed3f65c391` |
| rogue.example | `6e7a1cdd29b0b78fd13af4c5598feff4ef2a97166e3ca6f2e4fbfccd80505bf1` | `7599776c3085e3f9` |
| netops.example | `d04ab232742bb4ab3a1368bd4615e4e6d0224ab71a016baf8520a332c9778737` | `10ba682c8ad13513` |

The route: capability `netops.example/change.apply`. ORIGIN: Issued 1800000000000, Lifetime 60, Flags 0, Card Digest SHA-256 of the four letters `card`. Grant: Serial 1, Not Before 1799990000, Not After 1800090000, prefix `change.apply`, Max Extra Labels 1, origin `east.example`. Hop 1: east, direction 0, to hub. Hop 2: hub, direction 2, to noc.

| Message | Octets | Bytes, or SHA-256 of the bytes |
|---|---|---|
| KEEPALIVE | 8 | `4142010400080000` |
| End-of-RIB | 11 | `41420102000b0000000000` |
| OPEN from east to hub: hold time 3, role 3, Boot ID 0001020304050607, software `abr/0.1.0` | 46 | `41420101002e00000003030000010203040506070c656173742e6578616d706c65000b01096162722f302e312e30` |
| NOTIFICATION 4/0 with text `hold timer expired` | 28 | `41420103001c00000400686f6c642074696d65722065787069726564` |
| UPDATE that withdraws the capability | 39 | `4142010200270000001c1b6e65746f70732e6578616d706c652f6368616e67652e6170706c7900` |
| UPDATE with hop 1 | 321 | SHA-256 `2e22fb8b3b5a1b75994cc5d39444924b1e477c9639ba40c769272b4d53e55cbe` |
| UPDATE with hops 1 and 2 | 406 | SHA-256 `1a589ccf02de316e08dd3bf668fd6f8ac77e1576c4075e30a4785b438140abeb` |

The first UPDATE in full:

```
41420102 01410000 00001b6e 65746f70 732e6578 616d706c 652f6368 616e6765
2e617070 6c798001 002c0000 01a3185c 5000003c 00008367 cd66fdd1 36bba8ba
23f8805b b050dd62 89401c8e c3b0be44 a3c233ee f90d8002 0057010c 65617374
2e657861 6d706c65 0034750f 98bd59fc fca70f8a 045e7c12 cb870a85 8d0467ad
012ffdd9 18b0ec4a 659b7d40 1afe0d57 2c7a8f4c f03dccf5 b5e3b84b 5a284296
8f703033 0b4075cd 2beb9182 6500512c 0c800300 8c010110 ba682c8a d1351300
00000000 00000100 0000006b 49aaf000 0000006b 4b31900e 6e65746f 70732e65
78616d70 6c650c63 68616e67 652e6170 706c7901 0c656173 742e6578 616d706c
659795c8 07390125 c95b8111 e44aaae4 a69e7ebd dd8b4b79 05f15780 6f74b816
1c3433e9 34b3fac0 a9a1679e d28e431f 83078485 0011eb63 79f237a1 7c07ef04
0c
```

| Intermediate value | Hex |
|---|---|
| base | `8821dadfcefc3950b2e3288193fd1f7ca974c6b96d79785ea454ffe07ed3f0b1` |
| T(1) | `4f99c14eb6ef87faf6c5bdc9bf19f620769d6a67d2217cb70d53cba1191e072c` |
| Signature 1 | `a70f8a045e7c12cb870a858d0467ad012ffdd918b0ec4a659b7d401afe0d572c7a8f4cf03dccf5b5e3b84b5a2842968f7030330b4075cd2beb91826500512c0c` |
| Signature 2 | `6db3e8c1f378c3852afee582702d8d51f763eae64c17dc1e851937056b11b2151967ea6323f3c569acbbf88dda1c6c74d29ff077b710ff1b42bfdcdbc5fe7c02` |

What the checks must say about variations of this route:

| Change | Received by | Result |
|---|---|---|
| None, hops 1 and 2 | noc | Accepted |
| None, hops 1 and 2 | rogue | `bad_hop_signature` for hub |
| Safe flag set on the way | noc | `bad_hop_signature` for east |
| Card digest replaced | noc | `bad_hop_signature` for east |
| Direction of hop 1 changed to 1 | noc | `bad_hop_signature` for east |
| Hop 2 cut out, rogue signs after east | noc | `bad_hop_signature` for east |
| East's grant, path is only rogue | noc | `origin_mismatch` |
| Capability with two more labels | noc | `grant_too_specific` |
| Capability `netops.example/diag.path` with this grant | noc | `grant_capability` |
| Path east (0), hub (2), rogue (1), all signatures real | noc | `route_leak` |
