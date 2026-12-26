---
title: "The Agent Border Routing Protocol (ABRP)"
abbrev: ABRP
docname: draft-shih-agent-border-routing-00
category: exp
submissiontype: independent
ipr: trust200902
date: 2026-12-26
v: 3
keyword:
 - AI agents
 - A2A
 - path vector routing
 - route origin validation

author:
 -
    fullname: Hank Shih
    organization: Independent

normative:
  RFC5234:
  RFC6234:
  RFC7301:
  RFC8032:
  RFC9460:
  RFC9846:
  A2A:
    title: "Agent2Agent (A2A) Protocol Specification, Version 1.0.1"
    target: https://github.com/a2aproject/A2A
    author:
      org: The Linux Foundation
    date: 2026-05-28
  JSON-RPC:
    title: "JSON-RPC 2.0 Specification"
    target: https://www.jsonrpc.org/specification
    author:
      org: JSON-RPC Working Group
    date: 2013-01-04

informative:
  RFC4271:
  RFC4486:
  RFC4724:
  RFC6811:
  RFC7606:
  RFC7908:
  RFC7911:
  RFC8205:
  RFC8212:
  RFC8586:
  RFC9110:
  RFC9234:
  RFC9319:
  RFC9421:
  RFC9582:
  RFC9687:
  I-D.ietf-sidrops-aspa-verification:
  I-D.dunbar-dmsc-gw-scenarios-gap-analysis:
  I-D.wang-agent-gateway-interconnect-usecase-req:
  I-D.feng-nmrg-ain-architecture:
  I-D.mozleywilliams-dawn-dnsaid:
  NEXUS:
    title: "Nexus: An Execution Fabric for AI Agents Across Cloud, Edge, and Devices"
    target: https://arxiv.org/abs/2610.05709
    author:
      -
        fullname: Cary Chang
      -
        fullname: Jialin Zhou
    date: 2026-10-05
    seriesinfo:
      arXiv: "2610.05709"
  GAO-REXFORD:
    title: "Stable Internet routing without global coordination"
    author:
      -
        fullname: Lixin Gao
      -
        fullname: Jennifer Rexford
    date: 2001-12
    seriesinfo:
      "IEEE/ACM Transactions on Networking": "Volume 9, Number 6, pages 681-692"
      DOI: 10.1109/90.974523
  ABR:
    title: "Agent-Border-Router"
    target: https://github.com/hanksqt/Agent-Border-Router
    author:
      fullname: Hank Shih
    date: 2026-12

--- abstract

Organizations let AI agents do work for each other. A client that needs
such work has to find an agent that offers it, notice when that agent is
gone, and avoid agents that only claim to offer it. This document
describes the Agent Border Routing Protocol (ABRP), a path vector
protocol between the gateways of different organizations. ABRP announces
capabilities of agents the way BGP announces address prefixes. Every
route carries a signed permission of the owner of its namespace, and
every domain on the path signs its step and the direction of that step,
so forged origins, forged paths and route leaks can be refused. The
document also describes how gateways forward requests of the Agent2Agent
(A2A) protocol along these routes, and what they do when nobody can say
whether a request was carried out.

ABRP is an experiment. This document is not a standard and has not been
reviewed by the IETF.

--- middle

# Introduction

An operations center of one company asks agents of other companies to
apply a network change, to trace a path or to look up an indicator. Two
partners can apply the change. One of them stops working, or a third
company claims that it can do the change as well. The Agent2Agent
protocol {{A2A}} defines how a client talks to an agent that it already
knows. It does not say how to find another path or another provider, or
who may offer what.

Between networks, BGP {{RFC4271}} answers the same questions for address
prefixes, and years of operation have shown which attacks have to be
expected. This document takes over the parts of BGP that fit:

* The unit of routing is a domain, an organization with a DNS name.
* A route says that a capability can be reached, and over which domains.
* The path prevents loops, and it is what gets signed and checked.
* Relationships between domains (customer, provider, lateral peer)
  decide which routes are preferred and who hears about them.

Three things differ from BGP because a request to an agent is not a
packet:

* Only the gateway of the client looks for the longest match. All others
  forward by the exact name that it has chosen ({{route-selection}}).
* A request that may have been carried out is not sent again unless its
  provider has signed that this is harmless ({{failures}}).
* Every request has a time after which nobody may start it any more
  ({{headers}}).

ABRP is a control plane. Requests stay ordinary A2A requests over HTTPS,
and clients and agents need no changes.

## Related Work

{{I-D.dunbar-dmsc-gw-scenarios-gap-analysis}} names the missing protocol
between agent gateways as a gap.
{{I-D.wang-agent-gateway-interconnect-usecase-req}} collects requirements
for such gateways, and {{I-D.feng-nmrg-ain-architecture}} describes an
architecture with routing between agent domains. None of them defines a
protocol.

The routers of {{NEXUS}} exchange agent routes with a path vector, too.
They take routes only from peers that have been approved, and what such a
peer can do if it lies is not studied there. ABRP is for domains that do
not trust each other.

{{I-D.mozleywilliams-dawn-dnsaid}} publishes agents in DNS. That says
where something is, but not which of several providers to use, and not
whether it is alive. ABRP uses such records to find its neighbors
({{discovery}}).

## The Experiment

The questions of this experiment are whether routing between agent
gateways settles fast enough to hide the loss of a provider from its
clients, whether signed origins, paths and directions stop a domain that
lies, and what a gateway has to do so that a change is never carried out
twice. {{status}} names an implementation. The code points in this
document are for experiments between consenting parties
({{iana}}).

# Conventions and Terminology

{::boilerplate bcp14-tagged}

All numbers are in network byte order. In the descriptions of messages,
"length" always counts octets.

Domain:
: An organization, named by a DNS name such as east.example. It plays
  the part of an autonomous system in BGP.

Gateway:
: The border router of a domain. A domain has one gateway.

Neighbor:
: The domain at the other end of an ABRP session.

Relationship:
: What a neighbor is to a domain: its provider, its customer or its
  lateral peer.

Capability:
: Something that an agent can do. Its name has a namespace and a name
  within it, as in netops.example/change.apply.

Namespace:
: A DNS name whose holder decides who may offer the capabilities under
  it.

Trust anchor:
: The public key of the holder of a namespace, configured locally.

Grant:
: A signed statement of the holder of a namespace that a domain may
  announce a capability.

Route:
: An announcement that a capability can be reached, with its path and
  the proof for it.

Origin:
: The domain whose agent does the work. It is the first domain in the
  path.

First gateway:
: The gateway that receives a request from a client of its own domain.

Transit gateway:
: A gateway that forwards a request for others.

Origin gateway:
: The gateway that hands the request to the agent.

Follow-up:
: A request that names an existing task or context.

# Names {#names}

The names of capabilities and domains follow this grammar {{RFC5234}}:

~~~ abnf
capability = namespace "/" name
namespace  = domain
domain     = label 1*( "." label )
name       = label 0*7( "." label )
label      = alnum [ *61( alnum / "-" ) alnum ]
alnum      = %x61-7A / DIGIT    ; a to z in lower case, 0 to 9
~~~

A domain has at most 253 octets and a capability at most 255. Names are
compared octet by octet. Upper case is not allowed, so there is nothing
to normalize.

A capability A covers a capability B if both have the same namespace and
the labels of A's name are the first labels of B's name. So
netops.example/change.apply covers itself and
netops.example/change.apply.srlinux. It does not cover
netops.example/change.applyall, because labels are compared as a whole,
and it does not cover secops.example/change.apply.

A route for A means that the origin accepts requests for every
capability that A covers.

# Transport and Session Setup {#transport}

ABRP runs over TCP. The port comes from DNS ({{discovery}}). This
document uses 61179 as the default.

Both sides use TLS 1.3 {{RFC9846}} and present a certificate. The
application protocol name {{RFC7301}} is "abrp/1". Each side MUST check
that this name was selected, and close the connection if it was not.
Early data (0-RTT) MUST NOT be used.

The certificate of a gateway MUST contain the DNS name "gw." followed by
the name of its domain as a subject alternative name. The common name is
ignored.

The domain whose name sorts first, octet by octet, dials. The other one
listens, and it refuses connections from domains that should not dial.
So two connections can never cross, and there is no collision to
resolve.

A gateway accepts connections only from configured neighbors. It closes
all others without an ABRP message.

There is at most one session between two domains. If a new connection
from the same neighbor passes all checks of this section, it replaces the
old one, because the old one may be half open.

Both sides send OPEN at once. A side counts the session as established
only after it has received a valid OPEN and a KEEPALIVE. In TLS 1.3 a
client finishes the handshake before the server has checked its
certificate, so a connection that is open proves nothing before the first
ABRP message arrives.

# Messages

## Header

Every message starts with 8 octets:

~~~
 0                   1                   2                   3
 0 1 2 3 4 5 6 7 8 9 0 1 2 3 4 5 6 7 8 9 0 1 2 3 4 5 6 7 8 9 0 1
+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+
|        Magic (0x4142)         |  Version (1)  |     Type      |
+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+
|            Length             |           Reserved            |
+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+
~~~
{: #fig-header title="Message header"}

Magic:
: 0x4142, the letters AB.

Version:
: 1.

Type:
: 1 OPEN, 2 UPDATE, 3 NOTIFICATION, 4 KEEPALIVE. These are the numbers of
  BGP.

Length:
: The length of the whole message with its header, 8 to 16384.

Reserved:
: 0 when sent, ignored when received.

## OPEN {#open}

| Field | Octets | Value |
|-------|--------|-------|
| Hold Time | 2 | Seconds, at least 3 |
| Role | 1 | What the sender is to the receiver: 0 provider, 3 customer, 4 lateral peer |
| Reserved | 1 | 0 when sent, ignored when received |
| Boot ID | 8 | Random, chosen when the gateway starts |
| Domain | 1 + n | Length, then the domain of the sender |
| Parameters Length | 2 | Length of all parameters |
| Parameters | n | Any number of parameters |
{: #tab-open title="Fields of OPEN"}

The numbers for Role are those of {{RFC9234}}.

The Boot ID lets an operator see whether a neighbor has started again or
only the connection was lost.

Each parameter has a type (1 octet), a length (1 octet) and a value.
Type 1 is the name and version of the software in UTF-8, for display
only. Unknown parameters MUST be ignored.

A receiver checks an OPEN in this order, and answers the first check that
fails with the NOTIFICATION in parentheses:

1. The message can be parsed (2/1).
2. The domain is the one in the TLS certificate and the configured
   neighbor (2/2).
3. The roles fit: a provider with a customer, or a lateral peer with a
   lateral peer (2/11).
4. The hold time is 3 or more (2/6).

Both sides then use the lower one of the two hold times.

## UPDATE {#update}

An UPDATE withdraws any number of capabilities and announces at most one
route.

| Field | Octets | Value |
|-------|--------|-------|
| Withdrawn Length | 2 | Length of the withdrawn list |
| Withdrawn | n | Any number of: length (1), capability |
| Capability Length | 1 | 0 if nothing is announced |
| Capability | n | The announced capability |
| Attributes | rest | Only if a capability is announced |
{: #tab-update title="Fields of UPDATE"}

| Field | Octets | Value |
|-------|--------|-------|
| Flags | 1 | 0x80 critical, the others are reserved |
| Type | 1 | 1 ORIGIN, 2 PATH, 3 GRANT |
| Length | 2 | Length of the value |
| Value | n | |
{: #tab-attribute title="Fields of an attribute"}

ORIGIN, PATH and GRANT are critical, and each of them MUST appear exactly
once. An unknown attribute with the critical flag makes the route
unusable ({{errors}}). An unknown attribute without this flag MUST be
ignored and MUST NOT be passed on, because no signature covers it.

There is no next hop attribute. The next hop is always the neighbor that
has sent the route.

An UPDATE that withdraws nothing and announces nothing is the End-of-RIB
marker {{RFC4724}}: the first full table of the sender is complete.

### ORIGIN

The origin writes these 44 octets, and nobody changes them on the way.

| Field | Octets | Value |
|-------|--------|-------|
| Issued | 8 | Milliseconds since 1970-01-01 00:00 UTC |
| Lifetime | 2 | Seconds, 10 to 3600 |
| Flags | 1 | 0x01 safe, the others are reserved |
| Reserved | 1 | 0 when sent, ignored when received |
| Card Digest | 32 | SHA-256 of the agent card |
{: #tab-origin title="Value of ORIGIN"}

The safe flag says that requests for this capability only read, in the
sense of {{Section 9.2.1 of RFC9110}}. Asking twice does no harm. The
reserved bits of Flags are sent as 0 and ignored when received, but the
signatures cover them.

The digest is computed over the octets of the agent card exactly as the
agent serves it ({{cards}}).

### PATH

PATH lists the domains in the order in which the route has traveled, the
origin first.

| Field | Octets | Value |
|-------|--------|-------|
| Hop Count | 1 | 1 to 16 |
| then for each hop: | | |
| Domain | 1 + n | Length, then the domain that sent the route on |
| Direction | 1 | Where this hop has sent it: 0 up to its provider, 1 sideways to a lateral peer, 2 down to its customer |
| Key ID | 8 | Which key of the domain has signed |
| Signature | 64 | Ed25519, see {{signatures}} |
{: #tab-path title="Value of PATH"}

A Key ID is the first 8 octets of the SHA-256 digest {{RFC6234}} of the
raw public key.

### GRANT

The value is a copy of the grant that allows the origin to announce this
capability ({{grants}}).

## NOTIFICATION {#notification}

The fields are a code (1 octet), a subcode (1 octet) and a text of up to
200 octets of UTF-8, which is for logs only. The sender closes the
connection after it. The numbers follow BGP {{RFC4271}} {{RFC4486}}
{{RFC9234}} where a matching one exists.

| Code | Subcode | Meaning |
|------|---------|---------|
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
{: #tab-notifications title="NOTIFICATION codes"}

## KEEPALIVE

A header of type 4 and nothing else. It is due when a third of the hold
time has passed since the last message that this side has sent, whatever
that message was.

# Authentication of Routes

## Signatures on the Path {#signatures}

All signatures are Ed25519 {{RFC8032}}. In the following, lp8(x) is one
octet with the length of x, followed by x. The sign \|\| joins octets,
texts in quotes are ASCII, and \0 is one octet with the value zero.

~~~
base = SHA-256( "ABRP-ROUTE-V1\0"
                || lp8(capability)
                || value of ORIGIN
                || SHA-256(value of GRANT) )

T(1) = SHA-256( "ABRP-HOP-V1\0"
                || base
                || lp8(domain 1) || direction 1 || lp8(target 1)
                || key ID 1 )

T(i) = SHA-256( "ABRP-HOP-V1\0"
                || T(i-1)
                || lp8(domain i) || direction i || lp8(target i)
                || key ID i
                || signature i-1 )

signature i = Ed25519( signing key of domain i, T(i) )
~~~
{: #fig-signatures title="What a hop signs"}

The target of hop i is the domain of hop i+1. The target of the last hop
is the receiver itself. It is not sent, so a route that is shown to
anybody else does not verify. A receiver MUST compute the whole chain
with its own domain as the last target.

Each signature covers the one before it. So the capability, the fields of
ORIGIN, the grant, every domain, every direction and their order are all
fixed.

## Grants and Trust Anchors {#grants}

A grant is an object of its own:

| Field | Octets | Value |
|-------|--------|-------|
| Version | 1 | 1 |
| Algorithm | 1 | 1, Ed25519 |
| Key ID | 8 | Key of the holder of the namespace |
| Serial | 8 | Chosen by the holder, unique per namespace |
| Not Before | 8 | Seconds since 1970-01-01 00:00 UTC |
| Not After | 8 | Seconds since 1970-01-01 00:00 UTC |
| Namespace | 1 + n | Length, then the namespace |
| Prefix | 1 + n | Length, then the granted part of the name |
| Max Extra Labels | 1 | Labels a name may have beyond the prefix |
| Origin | 1 + n | Length, then the domain that may announce |
| Signature | 64 | Ed25519 over "ABRP-GRANT-V1\0" and all fields above |
{: #tab-grant title="Fields of a grant"}

A prefix of length 0 grants the whole namespace.

Every gateway has two local lists: trust anchors, which give the public
keys for each namespace, and domain keys, which give the public keys for
each domain. An entry MAY hold two keys, so that a key can be replaced
without a gap. How these lists are filled is out of scope.

Holders SHOULD set Max Extra Labels to 0. A higher value lets a forged
origin use the more specific names that nobody announces. {{RFC9319}}
describes the same problem for the maximum length of route origin
authorizations {{RFC9582}}.

There is no revocation. Grants SHOULD be short lived, for example 24
hours. A grant that has run out is noticed at the latest at the next
refresh of the route.

# Session State Machine {#fsm}

~~~
+--------+  dial timer (dialing side)            +--------------+
|        |-------------------------------------->|   CONNECT    |
|        |<--------------------------------------|              |
|        |  failure                              +--------------+
|        |                              TLS is up,  |
|        |                              checks pass v
|        |  connection (listening side)          +--------------+
|        |-------------------------------------->|  OPEN_SENT   |
|  IDLE  |<--------------------------------------|              |
|        |  failure                              +--------------+
|        |                              valid OPEN  |
|        |                                          v
|        |  failure                              +--------------+
|        |<--------------------------------------| OPEN_CONFIRM |
|        |                                       +--------------+
|        |                              KEEPALIVE   |
|        |                                          v
|        |  failure                              +--------------+
|        |<--------------------------------------| ESTABLISHED  |
+--------+                                       +--------------+
~~~
{: #fig-states title="States of a session"}

A failure is any error, a NOTIFICATION, a timer or a closed connection.
The transitions are:

T1:
: IDLE, the dial timer fires and this side dials. Find the neighbor
  ({{discovery}}), open TCP and TLS, start the connect timer. Next state:
  CONNECT.

T2:
: IDLE, a connection from a neighbor that should dial passes all checks
  of {{transport}}. Send OPEN, start the open timer. Next state:
  OPEN_SENT.

T3:
: IDLE, a connection from an unknown domain or from one that should not
  dial. Close it without a message. Next state: IDLE.

T4:
: CONNECT, TLS is up and all checks of {{transport}} pass. Send OPEN,
  start the open timer. Next state: OPEN_SENT.

T5:
: CONNECT, the connection was refused, timed out, or has a wrong
  certificate or protocol name. Raise the backoff, start the dial timer.
  Next state: IDLE.

T6:
: OPEN_SENT, an OPEN that passes all checks of {{open}}. Settle the hold
  time, send KEEPALIVE, start the hold timer. Next state: OPEN_CONFIRM.

T7:
: OPEN_SENT, an OPEN that fails a check. Send the NOTIFICATION of that
  check, close. Next state: IDLE.

T8:
: OPEN_SENT, an UPDATE or KEEPALIVE. Send 5/1, close. Next state: IDLE.

T9:
: OPEN_SENT, the open timer fires. Send 4/0, close. Next state: IDLE.

T10:
: OPEN_CONFIRM, a KEEPALIVE. Start with empty tables for this neighbor,
  announce every best route that it may have, then End-of-RIB. Next
  state: ESTABLISHED.

T11:
: OPEN_CONFIRM, an OPEN or UPDATE. Send 5/2, close. Next state: IDLE.

T12:
: ESTABLISHED, an UPDATE. Restart the hold timer and process the message.
  Next state: ESTABLISHED.

T13:
: ESTABLISHED, a KEEPALIVE. Restart the hold timer. Next state:
  ESTABLISHED.

T14:
: ESTABLISHED, a KEEPALIVE is due. Send it. Next state: ESTABLISHED.

T15:
: ESTABLISHED, an OPEN. Send 5/3, close. Next state: IDLE.

T16:
: ESTABLISHED, the neighbor announces more routes than it may. Send 6/1,
  close, and stay down for 60 s. Next state: IDLE.

T17:
: OPEN_CONFIRM or ESTABLISHED, the hold timer fires. Send 4/0 and reset
  the connection. Next state: IDLE.

T18:
: ESTABLISHED, a write makes no progress for the send hold time. Reset
  the connection without a message. Next state: IDLE.

T19:
: OPEN_SENT, OPEN_CONFIRM or ESTABLISHED, a NOTIFICATION. Log it, close.
  Next state: IDLE.

T20:
: OPEN_SENT, OPEN_CONFIRM or ESTABLISHED, a bad header or an UPDATE that
  cannot be split into fields. Send 1/1 to 1/4 or 3/1, close. Next state:
  IDLE.

T21:
: OPEN_SENT, OPEN_CONFIRM or ESTABLISHED, the connection is closed or
  reset. Next state: IDLE.

T22:
: Any state, the operator shuts the neighbor down. Send 6/2 if there is a
  connection, close it, do not dial and do not accept. Next state: IDLE.

T23:
: OPEN_SENT, OPEN_CONFIRM or ESTABLISHED, a new connection from the same
  neighbor passes all checks of {{transport}}. Send 6/7 on the old one
  and close it, send OPEN on the new one. Next state: OPEN_SENT.

Leaving ESTABLISHED always does three things, in this order: drop
everything that this neighbor has announced and everything that was
announced to it, choose new best routes for the capabilities concerned,
and end every request that waits for an answer from this neighbor with
OUTCOME_UNKNOWN ({{failures}}).

# Timers and Limits {#timers}

These are the values of the experiment. Values marked with an asterisk
affect other domains, so all of them should use the same.

| Name | Value |
|------|-------|
| Connect timer | 2 s for TCP and TLS together |
| Open timer | 5 s |
| Hold time * | 3 s offered, the lower offer wins |
| Keepalive | hold time / 3 |
| Send hold time | 2 x hold time |
| DNS lookup | 2 s, the question goes out again after 0.5 s |
| Dial backoff | 0.2 s, doubling up to 5 s, times a random factor of 0.75 to 1 |
| Route lifetime * | 60 s |
| Route refresh * | lifetime / 3 |
| Sweep | 1 s, drops expired routes and ends blocks |
| Clock difference allowed * | 5 s |
| Next hop block | 5 s |
| Routes per neighbor | 1000 |
| Hops * | 16, in PATH and in ABRP-Via |
| Agent probe | every 1 s, timeout 1 s. 3 failures in a row mean down, 3 successes mean up again |
| Request to next hop | connect 1 s, read 60 s, write 5 s |
| Start limit of a request * | 10 s |
| Retry waits | 50, 100, 200 ms |
| HTTP connections kept open | server 75 s, client 20 s |
| Request body | 1 MiB |
| Answer body | 10 MiB, streams have no limit |
| Remembered tasks and contexts | 10,000 per gateway |
| Task and context ids | 256 characters |
{: #tab-timers title="Timers and limits"}

The backoff goes back to 0.2 s after a session that lasted 10 s. The send
hold time follows {{RFC9687}}. When a gateway starts, one good probe of an
agent is enough. The time to connect to the next hop includes the TLS
handshake. A longer request body gets HTTP status 413, and a longer
answer ends as OUTCOME_UNKNOWN ({{failures}}).

A client side MUST give up an idle HTTP connection earlier than the
server side. Otherwise a request can meet a connection that the server is
just closing, and then nobody knows whether it was read.

# Route Processing

As in BGP, a gateway keeps what each neighbor has announced
(Adj-RIB-In), the best route for each name (Loc-RIB) and what it has told
each neighbor (Adj-RIB-Out).

## Checks on a Received Route {#checks}

The checks run in this order and stop at the first failure. A refused
route stays in Adj-RIB-In with its reason and is never used. It is judged
again when keys or policy change.

| No. | Reason | The route is refused if |
|-----|--------|-------------------------|
| 1 | first_hop_mismatch | the last domain in PATH is not the neighbor that sent it |
| 2 | loop | the domain of the receiver is in PATH |
| 3 | duplicate_domain | a domain appears twice |
| 4 | from_future | Issued is more than 5 s ahead |
| 5 | expired | Issued plus Lifetime is in the past |
| 6 | policy_denied | the import list for this neighbor does not cover the capability |
| 7 | grant_malformed | the grant cannot be parsed, or its version or algorithm is unknown |
| 8 | grant_namespace | the grant is for another namespace |
| 9 | no_trust_anchor | there is no key for this namespace |
| 10 | grant_unknown_key | the Key ID is not one of the keys of the namespace |
| 11 | grant_bad_signature | the signature of the grant does not verify |
| 12 | grant_expired | the time is outside Not Before and Not After |
| 13 | grant_capability | the capability does not start with the granted prefix |
| 14 | grant_too_specific | it has more extra labels than allowed |
| 15 | origin_mismatch | the first domain in PATH is not the one the grant names |
| 16 | no_key | there is no key for a domain in PATH |
| 17 | unknown_key | the Key ID of a hop is not one of the keys of that domain |
| 18 | bad_hop_signature | the signature of a hop does not verify |
| 19 | direction_mismatch | the direction of the last hop does not fit the relationship with it |
| 20 | route_leak | the directions are not any number of 0, then at most one 1, then any number of 2 |
{: #tab-reasons title="Reasons for refusing a route"}

A gateway MUST run all checks.

For check 19, a customer sends up (0), a lateral peer sideways (1) and a
provider down (2).

Check 20 is the valley-free rule. {{RFC7908}} describes the leaks that
break it, and {{RFC9234}} and
{{I-D.ietf-sidrops-aspa-verification}} work against them in BGP. ABRP has
the direction of every hop under its signature, so any receiver can check
the whole path.

## Choosing the Best Route

For each name, among all routes that have passed the checks and whose
neighbor is not blocked ({{life}}):

1. The highest preference wins: local agent 1000, from a customer 300,
   from a lateral peer 200, from a provider 100. An operator MAY add 0 to
   99 for a neighbor.
2. Then the shortest PATH wins.
3. Then the lowest domain name of the neighbor wins, octet by octet.

So there is exactly one best route for each name, and the same input
always gives the same result. An operator cannot lift a route into the
next band. Together with the export rules below, and if nobody is a
provider of its own provider, this is what makes the routes settle
{{GAO-REXFORD}}.

## Export Rules {#export}

A gateway announces its best route for a name to a neighbor only if all
of these hold:

1. The domain of the neighbor is not in the path.
2. {{tab-export}} allows it.
3. The export list for this neighbor covers the capability. Without a
   list nothing is announced {{RFC8212}}.

| The best route came from | To a customer | To a lateral peer | To a provider |
|--------------------------|---------------|-------------------|---------------|
| a local agent | yes | yes | yes |
| a customer | yes | yes | yes |
| a lateral peer | yes | no | no |
| a provider | yes | no | no |
{: #tab-export title="Which routes are passed on"}

Before sending, the gateway appends its own hop: its domain, the
direction for this neighbor, its Key ID and its signature.

## Life of a Route {#life}

Start:
: An agent becomes healthy. The origin gateway signs an ORIGIN and
  announces the route.

Refresh:
: After a third of the lifetime the origin signs a new Issued time. The
  new route replaces the old one everywhere. Only the origin can extend
  the life of a route.

Change:
: A new agent card gives a new digest and an immediate announcement.

Withdraw:
: Sent at once when the best route is gone or may no longer be
  announced.

Expire:
: A route whose lifetime has run out MUST be dropped, even if nobody has
  withdrawn it. This limits the harm of a transit that hides a
  withdrawal.

Block:
: If a connection to a next hop fails while a request is forwarded, all
  routes through that neighbor are out of the choice for 5 s, and
  neighbors are told about the new best route. This is faster than the
  hold timer.

Drain:
: The operator withdraws a local capability while its agent goes on
  working. Requests that still arrive for it are served.

## Sending Updates

A sender SHOULD NOT queue messages. For each neighbor it keeps a list of
the names that need another look, in order and without duplicates. When
the connection can take data, it takes the next name, works out what the
neighbor should know now, compares that with what it has sent last, and
sends an announcement, a withdrawal or nothing. If a route changes ten
times while the connection is busy, the neighbor sees only the last
state. There is no timer between two advertisements.

## Error Handling {#errors}

| What is wrong | Reaction |
|---------------|----------|
| The header, or an UPDATE that cannot be split into the withdrawn list and the capability | NOTIFICATION, the connection is closed |
| An attribute is missing, there twice, too short, too long, or unknown and critical; the hop count, the lifetime or a direction is out of range | Treat as withdraw {{RFC7606}}: the old route of this neighbor for the capability is removed, the session stays |
| A capability or domain that breaks the grammar of {{names}} | The route is not used. If the capability itself is well formed, the old route of this neighbor for it is removed. The session stays |
| A check of {{checks}} fails | The route is kept but not used |
{: #tab-errors title="Reactions to errors in routes"}

# Forwarding Requests

## URLs and Callers {#urls}

A gateway serves two kinds of URLs over HTTPS. DOMAIN is its own domain,
and NAMESPACE/NAME is a capability:

LAN side:
: https://gw.DOMAIN:PORT/cap/NAMESPACE/NAME for the clients of its own
  domain. They present a certificate whose name lies directly below
  DOMAIN.

WAN side:
: https://gw.DOMAIN:PORT/fwd/NAMESPACE/NAME for configured neighbors.
  They present the certificate of their gateway.

Below either URL, /.well-known/agent-card.json returns the agent card
({{cards}}). On the LAN side, /catalog lists the names that have a valid
route now, each with its safe flag. A slash at the end of a URL is
ignored, because some A2A clients add one.

Requests are JSON-RPC {{JSON-RPC}} requests of A2A. The body is passed on
octet by octet, and streams are passed on as they arrive.

The first gateway accepts only these methods: SendMessage,
SendStreamingMessage, GetTask, ListTasks, CancelTask and
SubscribeToTask. It answers methods about push notification
configurations with -32003, GetExtendedAgentCard with -32004 and all
others with -32601.

## Which Route a Request Uses {#route-selection}

First gateway, new request:
: It takes the best route of the longest announced name that covers the
  requested one. It writes the announced name into the URL for the next
  gateway and the origin of the route into ABRP-Origin.

Every later gateway:
: It MUST use the best route for exactly the name in the URL that starts
  at exactly this origin. It MUST NOT look for a longer match or for
  another provider. If there is no such route, it answers NO_ROUTE, and
  the first gateway chooses again.

First gateway, follow-up:
: See {{followups}}.

For a request of a neighbor, a gateway uses only routes that rules 2 and
3 of {{export}} allow it to announce to that neighbor. For all others it
answers NO_ROUTE. So an export list also says who may use a capability.

A gateway that does not check routes cannot pull requests to a hijacker
that way. The first gateway has refused the hijacked name, and later ones
do not look for a more specific one.

## Header Fields Between Gateways {#headers}

| Field | Meaning |
|-------|---------|
| ABRP-Via | The domains that the request has passed, in order. Each gateway adds its own at the end |
| ABRP-Requested | The capability that the client has asked for. It can be more specific than the announced name |
| ABRP-Origin | The domain whose agent has to answer |
| ABRP-Start-By | Milliseconds since 1970-01-01 00:00 UTC. No gateway may send the request on after this time |
| ABRP-Served-By | In an answer: the domain whose agent has answered |
{: #tab-headers title="Header fields"}

A gateway MUST remove all of these fields from a request of a client,
except for ABRP-Start-By. The first gateway sets ABRP-Start-By to 10 s
after it has received the request. If the client has sent an earlier
time, it uses that one, so a client can only shorten the limit.

On the WAN side the last entry of ABRP-Via MUST be the domain in the
certificate of the caller. Otherwise the answer is NOT_PERMITTED.

A gateway that finds itself in ABRP-Via, or finds 16 entries, answers
LOOP_DETECTED. {{RFC8586}} does the same for content delivery networks.

Right before a gateway sends a request on, to another gateway or to an
agent, it MUST compare ABRP-Start-By with its own clock. If the time has
passed, it answers TOO_LATE and does nothing else. Without this rule TCP
can deliver a request long after everybody has given it up, for example
when a broken link comes back.

Only these other header fields of a request are passed on: Content-Type,
Accept, A2A-Version, A2A-Extensions and traceparent. Credentials of a
client never leave its domain. Of an answer, Content-Type, Cache-Control,
A2A-Extensions and ABRP-Served-By come back.

## One Body, Two Parsers

A gateway reads the ids of tasks and contexts from a body that the agent
parses again. Both have to see the same task. A gateway accepts the names
of these fields in JSON and in A2A's protocol buffer definition, as
contextId and context_id. It MUST refuse a request in which a member
appears twice, in which both names of one field appear, or in which a name
differs from them only in case or in underscores.

## Failures and Retries {#failures}

| What happened | Was it done? | The first gateway |
|---------------|--------------|-------------------|
| There is no route | No | waits 50, 100 and 200 ms and looks again |
| The connection to the next hop fails, or its TLS handshake takes over 1 s | No | blocks that neighbor for 5 s and tries the next best route |
| The next gateway answers NO_ROUTE, NEXT_HOP_UNREACHABLE or LOOP_DETECTED | No | tries again |
| The request was sent, and then the connection broke, the read timer ran out or the target was declared down | Unknown | tries again if the capability is safe, otherwise stops |
| The next gateway answers OUTCOME_UNKNOWN | Unknown | the same |
| A gateway finds that the start limit has passed | No | stops |
| The agent answers, with a result or with an error of its own | Yes | passes the answer on |
{: #tab-failures title="What the first gateway does after a failure"}

The first gateway makes at most four attempts for one request. Transit
and origin gateways MUST NOT retry. Otherwise delays and duplicates would
multiply at every hop.

After an unknown outcome the first gateway MUST NOT send the request
again unless the safe flag of its route is set. Once an attempt has ended
as unknown, only an answer of an agent changes that. If the next attempt
ends with NO_ROUTE, the client still gets OUTCOME_UNKNOWN, because the
first one may have been carried out.

A stream that breaks after its first event ends with one last event that
carries OUTCOME_UNKNOWN. It is never retried, because the client already
has a part of an answer.

When an agent is declared down or a session ends, requests that wait for
it end at once. They do not wait for the read timer.

An error with ABRP-Served-By is the agent's own, whatever its code, and
nobody tries again. Without this field the error comes from the next
gateway.

## Error Codes {#codes}

Errors are JSON-RPC errors with HTTP status 200. Each of them carries a
google.rpc.ErrorInfo object, as A2A defines it, with the domain "abrp",
the name from {{tab-codes}} as the reason, and what was tried in its
metadata.

| Code | Name | Meaning |
|------|------|---------|
| -31501 | NO_ROUTE | No valid route covers this capability. Nothing was done |
| -31502 | NEXT_HOP_UNREACHABLE | The next gateway or agent has refused the connection. Nothing was done |
| -31503 | OUTCOME_UNKNOWN | The request was sent and no answer came |
| -31504 | TASK_OWNER_UNREACHABLE | The domain that owns this task cannot be reached. The task is not moved |
| -31505 | LOOP_DETECTED | The request has come back to a gateway that it had passed |
| -31506 | NOT_PERMITTED | The caller is not a neighbor, not a client of this domain, or lies about where it comes from |
| -31507 | TOO_LATE | The request has reached a gateway after its start limit. Nothing was done |
{: #tab-codes title="Error codes"}

These codes lie outside the ranges that JSON-RPC reserves (-32768 to
-32000) and that A2A uses.

## After OUTCOME_UNKNOWN {#unknown}

A client SHOULD put a context id of its own, a UUID, into every request
that changes something. Then it can find out what has happened:

1. Wait until 15 s after the request was sent. That is the start limit
   and the allowed clock difference. From then on no gateway can start it
   any more.
2. Call ListTasks with that context id. It goes to the domain that got
   the request ({{followups}}).
3. If the task is listed, its state is the answer.
4. If the list is empty, ask again after 5 s, because an agent that was
   frozen may still have the request in a buffer. A second empty list
   means that the request was never carried out, and sending it again is
   safe.
5. TASK_OWNER_UNREACHABLE and all other errors mean that the outcome is
   still unknown.

Step 4 trusts the memory of the agent. An agent that offers something
that is not safe MUST know a task before it starts to work on it, and
MUST still know it after a crash. An agent that drops old tasks MUST
answer an unknown context id with an error from then on.

The same steps work when the connection between the client and its own
gateway has broken. For that case the client SHOULD send ABRP-Start-By
itself, because a frozen first gateway has not set one yet.

A request that waits for its result ends as OUTCOME_UNKNOWN after 60 s of
silence. For longer work a client sets returnImmediately in the
configuration of SendMessage, gets the id of the task at once and asks
with GetTask, or it uses a stream.

## Follow-ups {#followups}

A2A keeps state at the agent, so a follow-up has to reach the agent that
owns the task. The path to it does not matter.

1. For each task id and context id that it sees in an answer, the first
   gateway remembers which client has asked, which domain is the origin,
   and under which announced name. It remembers a context id that the
   client has chosen before it sends the request on. If another attempt
   goes to another origin, the new origin replaces the old one. If the
   request was certainly not carried out, the entry is removed again.
2. The origin gateway remembers in the same way which domain has asked,
   which is the first entry of ABRP-Via. Transit gateways remember
   nothing.
3. For a follow-up the first gateway takes the origin from its memory and
   uses the best route that starts at that origin, even if the route of
   another provider is better now.
4. If no route to the origin is left after the waits of {{failures}}, the
   answer is TASK_OWNER_UNREACHABLE. This also happens if the owner is
   alive but no neighbor tells about it any more, because a gateway
   announces only its best route for a name. BGP closes the same gap with
   {{RFC7911}}.
5. At the first and at the origin gateway, a task id that is unknown or
   belongs to somebody else gets A2A's own error -32001 (task not found).
   Both cases MUST look the same.
6. An unknown context id is allowed in a new message, because A2A lets
   clients choose one. A known one of somebody else gets -32001.
7. ListTasks goes to the best route, or to the owner of the given context
   id. The first and the origin gateway MUST remove every task whose id
   and context do not belong to the caller.
8. This memory MUST survive a restart of the gateway. If the entry for a
   context id cannot be stored before sending, the gateway answers -32603
   and does not send the request. Once the memory has had to drop its
   oldest ids, ListTasks with an unknown context id gets -32001 as well.
   In both cases an empty list would say that nothing was done, and
   nobody could know that.

An id with more than 256 characters gets -32602 in a request. In an
answer it is not remembered.

## Agent Cards {#cards}

The origin gateway fetches the card with every probe of its agent and
puts the SHA-256 digest of the raw octets into ORIGIN. The WAN side
returns these octets unchanged at every hop, for requests with the same
ABRP header fields as in {{headers}}.

The first gateway MUST compare the digest with the signed one. If they
differ, it asks again after 100 ms, up to three times, because the agent
may just have changed its card. Then it answers with HTTP status 502.

For its client the first gateway then edits a copy. supportedInterfaces
becomes one JSON-RPC entry with the LAN URL of the gateway. The
signatures member is removed because the content has changed, and
pushNotifications and extendedAgentCard become false.

Other failures of a request for a card are HTTP errors: 404 if there is
no route, 502 if the next hop cannot be reached, 403 if the caller may
not ask, 400 for bad header fields and 508 for a loop.

# Finding a Neighbor {#discovery}

A gateway looks up the SVCB records {{RFC9460}} of its neighbor's gateway
name. For the neighbor east.example:

~~~
gw.east.example. 60 IN SVCB 1 . (
    alpn="abrp/1" port=61179 ipv4hint=203.0.113.6 key65402="abrp" )
gw.east.example. 60 IN SVCB 2 . (
    alpn="http/1.1" port=8443 ipv4hint=203.0.113.6 key65402="a2a"
    key65409="agent-card.json" )
~~~
{: #fig-svcb title="Records of a gateway"}

The record with key65402="abrp" gives the address and port for sessions,
the one with "a2a" those of the WAN side. Both are needed. Of several
records for the same protocol the one with the lowest SvcPriority
counts.

A record is ignored if its alpn does not contain "abrp/1" or "http/1.1",
if port or ipv4hint is missing, or if it lists a mandatory parameter that
is not one of these ({{Section 8 of RFC9460}}).

Key 65402 is the parameter for the agent protocol in the software of
{{I-D.mozleywilliams-dawn-dnsaid}}. It lies in the range for private use,
so the number has to be configurable. Key 65409 is for clients of that
software. A gateway does not read it.

A gateway looks the records up before every dial, and again for its
requests when their time to live has passed, after 60 s at the latest. If
a lookup fails, it uses the last known answer. A request never waits for
DNS, except for the first one if nothing is known yet.

DNS is not trusted here. A forged answer can lead to a wrong address, but
that host cannot present a certificate for the name of the gateway.

# Implementation Status {#status}

{::boilerplate rfc7942}

Agent-Border-Router {{ABR}} is an implementation in Python by the author
of this document. It covers all of this document and is available under
the MIT license. Its repository also has a model of the route exchange in
TLA+, a dissector for Wireshark, the test vectors of {{vectors}}, and a
report about failures and attacks in a small network of containers. The
official A2A conformance kit runs through it across three domains. It is
an experiment and not meant for production.

No second implementation is known, so nobody has tested yet whether two
of them understand this document in the same way.

# Operational Considerations

Drain a capability before its agent stops. Without that, requests under
way end as OUTCOME_UNKNOWN: as many as the rate of requests times the
duration of the work.

Replace a signing key in three steps: add the new public key at every
domain, switch to the new private key, remove the old public key.

Watch for refused routes. In a healthy network the reasons route_leak,
origin_mismatch and bad_hop_signature never come up by accident.

Keep clocks within 5 s of each other. The lifetimes of routes and grants
and the start limits of requests compare times of different machines.

The hold time of 3 s assumes gateways that get enough CPU time. On busy
machines, raise it on both sides.

Nobody may be a provider of its own provider, not even over several
steps. Otherwise the routes may never settle. ABRP cannot find such a
circle.

# Security Considerations

## Origins and Paths

A domain that announces a capability without a grant is refused by checks
7 to 15. Whoever holds the key of a namespace decides who gets a grant.

Grants alone correspond to origin validation in BGP {{RFC6811}}. An
attacker can still put the real origin in front of itself. The signatures
on the path (checks 16 to 18) stop that, as BGPsec {{RFC8205}} does, and
they also stop a path that was shortened or changed.

Valid signatures do not stop a leak. The signed directions do (checks 19
and 20). Two neighboring domains that lie together can still hide a leak
between them.

A more specific name wins before anything else is compared. A grant with
Max Extra Labels above 0 allows names that nobody announces. The
signatures on the path still name the real origin, so an attacker cannot
use them.

An old route can be sent again after it was withdrawn, and a transit can
hide a withdrawal. Both end with the lifetime of the route, which only
its origin can extend. In that time requests fail or take another route.

Whoever steals a signing key can sign until every other domain has
removed the old public key.

## Transit Domains

Transit gateways read the requests and answers that they forward, and
they can change them or invent the first entry of ABRP-Via. This document
does nothing about that. Signatures over the whole request {{RFC9421}}
could protect it from changes. Until then, a domain has to choose its
providers with care. A transit also learns the ids of the tasks that pass
through it.

A transit can drop requests. A transit that does not check routes harms
itself, but not the choice of the first gateway ({{route-selection}}).

## Tasks of Others

Agents have no notion of the client behind a gateway, so the gateways
keep the tasks of different clients and domains apart ({{followups}}). An
agent MUST accept only its own gateway. An unknown id and an id of
somebody else look the same, so nobody can probe for them.

One client can push the ids of others out of the memory of a gateway. The
gateway then refuses to answer questions about ids that it does not know.

## Requests That Run Twice or Late

The rules of {{failures}} and the start limit make sure that no gateway
starts a change twice or late. What remains is a client that sends a
request again without asking, an agent that was frozen itself and starts
what it had already received, and an agent that forgets its tasks in a
crash.

## Resources

The limit for routes per neighbor, the order of the checks and one turn
for each update keep a neighbor from stopping a gateway. Below that limit
it can still cause a lot of signature checks. There is no limit for the
rate of updates.

## Names and Models

A capability name comes from another organization. If a client lets a
language model choose a capability, it SHOULD show the model only names
and descriptions that its own operator has written, and treat its answer
as a choice from that list.

# IANA Considerations {#iana}

This document has no IANA actions.

Port 61179 lies in the dynamic range. The protocol name "abrp/1" and the
SVCB parameters 65402 and 65409 are not registered and serve only for
experiments. A later version for wider use would need a port, a protocol
name, and registries for message types, attribute types, NOTIFICATION
codes and grant algorithms.

--- back

# Test Vectors {#vectors}

The seeds of the private Ed25519 keys are 32 equal octets: 0x01 for
east.example, 0x02 for west.example, 0x03 for hub.example, 0x04 for
noc.example, 0x05 for rogue.example and 0x11 for the namespace
netops.example.

~~~
east.example
  public key  8a88e3dd 7409f195 fd52db2d 3cba5d72
              ca6709bf 1d94121b f3748801 b40f6f5c
  Key ID      34750f98 bd59fcfc
west.example
  public key  8139770e a87d175f 56a35466 c34c7ecc
              cb8d8a91 b4ee37a2 5df60f5b 8fc9b394
  Key ID      6a3803d5 f059902a
hub.example
  public key  ed4928c6 28d1c2c6 eae90338 90599561
              2959273a 5c63f936 36c14614 ac8737d1
  Key ID      b62e867f a2f33afe
noc.example
  public key  ca93ac17 05187071 d67b83c7 ff0efe81
              08e8ec45 30575d77 26879333 dbdabe7c
  Key ID      c5b940ed 3f65c391
rogue.example
  public key  6e7a1cdd 29b0b78f d13af4c5 598feff4
              ef2a9716 6e3ca6f2 e4fbfccd 80505bf1
  Key ID      7599776c 3085e3f9
netops.example
  public key  d04ab232 742bb4ab 3a1368bd 4615e4e6
              d0224ab7 1a016baf 8520a332 c9778737
  Key ID      10ba682c 8ad13513
~~~
{: #fig-keys title="Keys"}

The route is for the capability netops.example/change.apply. ORIGIN:
Issued 1800000000000, Lifetime 60, Flags 0, Card Digest the SHA-256
digest of the four letters "card". Grant: Serial 1, Not Before
1799990000, Not After 1800090000, prefix change.apply, Max Extra Labels
1, origin east.example. Hop 1 is east.example with direction 0, sent to
hub.example. Hop 2 is hub.example with direction 2, sent to noc.example.

~~~
KEEPALIVE, 8 octets:
  41420104 00080000

End-of-RIB, 11 octets:
  41420102 000b0000 000000

OPEN from east.example to hub.example with Hold Time 3, Role 3,
Boot ID 0001020304050607 and the software abr/0.1.0, 46 octets:
  41420101 002e0000 00030300 00010203
  04050607 0c656173 742e6578 616d706c
  65000b01 09616272 2f302e31 2e30

NOTIFICATION 4/0 with the text "hold timer expired", 28 octets:
  41420103 001c0000 0400686f 6c642074
  696d6572 20657870 69726564

UPDATE that withdraws the capability, 39 octets:
  41420102 00270000 001c1b6e 65746f70
  732e6578 616d706c 652f6368 616e6765
  2e617070 6c7900

UPDATE with hop 1, 321 octets:
  41420102 01410000 00001b6e 65746f70
  732e6578 616d706c 652f6368 616e6765
  2e617070 6c798001 002c0000 01a3185c
  5000003c 00008367 cd66fdd1 36bba8ba
  23f8805b b050dd62 89401c8e c3b0be44
  a3c233ee f90d8002 0057010c 65617374
  2e657861 6d706c65 0034750f 98bd59fc
  fca70f8a 045e7c12 cb870a85 8d0467ad
  012ffdd9 18b0ec4a 659b7d40 1afe0d57
  2c7a8f4c f03dccf5 b5e3b84b 5a284296
  8f703033 0b4075cd 2beb9182 6500512c
  0c800300 8c010110 ba682c8a d1351300
  00000000 00000100 0000006b 49aaf000
  0000006b 4b31900e 6e65746f 70732e65
  78616d70 6c650c63 68616e67 652e6170
  706c7901 0c656173 742e6578 616d706c
  659795c8 07390125 c95b8111 e44aaae4
  a69e7ebd dd8b4b79 05f15780 6f74b816
  1c3433e9 34b3fac0 a9a1679e d28e431f
  83078485 0011eb63 79f237a1 7c07ef04
  0c

SHA-256 of the UPDATE with hops 1 and 2, 406 octets:
  1a589ccf 02de316e 08dd3bf6 68fd6f8a
  c77e1576 c4075e30 a4785b43 8140abeb
~~~
{: #fig-messages title="Messages"}

~~~
base:
  8821dadf cefc3950 b2e32881 93fd1f7c
  a974c6b9 6d79785e a454ffe0 7ed3f0b1

T(1):
  4f99c14e b6ef87fa f6c5bdc9 bf19f620
  769d6a67 d2217cb7 0d53cba1 191e072c

signature 1:
  a70f8a04 5e7c12cb 870a858d 0467ad01
  2ffdd918 b0ec4a65 9b7d401a fe0d572c
  7a8f4cf0 3dccf5b5 e3b84b5a 2842968f
  7030330b 4075cd2b eb918265 00512c0c

signature 2:
  6db3e8c1 f378c385 2afee582 702d8d51
  f763eae6 4c17dc1e 85193705 6b11b215
  1967ea63 23f3c569 acbbf88d da1c6c74
  d29ff077 b710ff1b 42bfdcdb c5fe7c02
~~~
{: #fig-values title="Values on the way"}

| Change | Receiver | Result |
|--------|----------|--------|
| none | noc.example | accepted |
| none | rogue.example | bad_hop_signature for hub.example |
| safe flag set on the way | noc.example | bad_hop_signature for east.example |
| Card Digest replaced | noc.example | bad_hop_signature for east.example |
| direction of hop 1 changed to 1 | noc.example | bad_hop_signature for east.example |
| hop 2 cut out, rogue.example signs after east.example | noc.example | bad_hop_signature for east.example |
| the grant for east.example, but only rogue.example in the path | noc.example | origin_mismatch |
| capability with two more labels | noc.example | grant_too_specific |
| capability netops.example/diag.path with this grant | noc.example | grant_capability |
| path east.example (0), hub.example (2), rogue.example (1), all signatures real | noc.example | route_leak |
{: #tab-variations title="What the checks say about variations of the route"}

# Acknowledgments
{:unnumbered}

The design follows BGP and the work on its security in the IDR and SIDROPS
working groups.
