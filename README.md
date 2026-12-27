# Agent-Border-Router

A border router for AI agents: it speaks ABRP, a small BGP style protocol, so requests move to another provider when an agent or a link dies, and hijacked, forged or leaked routes are refused.

<!-- headline, written by make report -->

- The agent of a partner dies: 0 of 240 requests fail, and after 0.20 s (0.19 to 0.20) another company answers.
- A partner claims a route that is not theirs: without checks they get 100 of 100 requests, and with signed grants 0.
- A gateway dies while an agent works on changes: 10 of them run twice if everything is sent again, and 0 with ABRP.

![Failed requests over time](docs/img/baselines.svg)

<!-- end of headline -->

## The problem

The operations center of noc.example asks agents of other companies to do work: apply a network change, trace a path, look up an indicator. Two of its partners, east and west, can both apply changes. If noc has the URL of east's agent in a config file, every request fails after that agent dies, until somebody edits the file. A third partner can say that it applies changes too, and noc has no way to tell whether anybody ever allowed that. And when a connection breaks in the middle of a change, noc can only guess whether sending it again would apply it twice.

Companies had the first two problems with IP prefixes long before there were agents, and BGP with RPKI and BGPsec is what came out of it. I took the parts that fit and built a protocol for agents from them.

## How it works

Every company runs a gateway. Gateways tell their neighbors which capabilities they can reach, and they pass [A2A 1.0](https://github.com/a2aproject/A2A) requests on along the best route. Clients and agents are ordinary A2A software and don't need to know about it.

```
control plane   gw-noc <=== ABRP, TCP 61179, TLS 1.3 ===> gw-hub <=== ABRP ===> gw-east
data plane      client ---> gw-noc ------ HTTPS 8443 -----> gw-hub --------------> gw-east ---> agent
```

This is one route, as `abr show route netops.example/change.apply` prints it on gw-noc:

```
* via hub.example, preference 100, safe no, age 4 s of 60 s
  path:         hub.example down, east.example up
  grant:        netops.example/change.apply
  extra labels: 1
  origin:       east.example
  valid from:   2026-12-27 02:49:57 UTC
  valid until:  2026-12-28 02:54:57 UTC
  serial:       1
  key id:       ed56cf9ab04ce8ea
  card digest:  2512e3ae189273cf0aa4183a5c9fd834627408f22d7777eaa9c06b866ffedf40
  checks:       all passed
```

| Field | Meaning |
|---|---|
| `*` | A route that noc can use. The best one has `*>`, and here that is the direct route from east with preference 200 |
| `via` | The neighbor that sent the route. Requests go there next |
| `preference` | Comes from the relationship. hub is a provider of noc, so 100 |
| `safe` | `no` means the agent changes something. No gateway repeats such a request if it might already have been done |
| `age` | east signs the route again every 20 s. After 60 s without that it is gone |
| `path` | The nearest domain first. Each one has signed its entry: east sent the route up to its provider, and hub sent it down to its customer noc. If somebody sent it up or sideways after that, it would be a leak |
| `grant`, `origin` | netops.example owns these names. It allows east to offer `change.apply` and names with one more label, such as `change.apply.srlinux` |
| `valid`, `serial`, `key id` | How long this grant counts, its number, and the key it was signed with |
| `card digest` | SHA-256 of the agent's A2A card. noc refuses a card that doesn't match |
| `checks` | noc made all 20 checks and none failed. For a refused route this line says which one did |

If you know BGP, you know most of this already:

| BGP | ABRP |
|---|---|
| AS number | Domain name, such as `east.example` |
| IP prefix, longest match | Capability name, longest label match: `change.apply.srlinux` beats `change.apply` |
| AS_PATH | PATH, with the same rule against loops |
| OPEN, UPDATE, NOTIFICATION, KEEPALIVE | The same four, with the same type numbers |
| Hold time of 90 or 180 s | 3 s |
| LOCAL_PREF | A fixed band for each relationship: customer 300, lateral peer 200, provider 100 |
| ROA and origin validation | A grant, signed by the owner of the namespace and carried inside the route |
| BGPsec | Every domain signs its hop, and the signature names the next domain |
| Roles, Only to Customer | Every hop also signs whether it sent the route up, sideways or down |
| Default deny of RFC 8212 | The same. Without an import or export list nothing passes |

Requests need rules that packets don't. If a gateway loses the connection after it has sent a change, nobody knows whether the agent did it. ABRP then answers `OUTCOME_UNKNOWN` and does not send the change to somebody else, and the client can ask the same agent later what happened. Every request also carries a time after which no gateway may start it, because TCP can deliver it long after the client has given up.

## The lab

Five companies, each with a gateway and an agent or a client, as 12 containers. `inet` is a plain router in the middle, where I cut links, add delay and capture packets.

```
                 +------------------- inet, dns -------------------+
                 |          |           |           |              |
              gw-noc     gw-east     gw-west     gw-hub        gw-rogue
                 |          |           |           |              |
              noc-ops   agent-east  agent-west  agent-hub    agent-rogue
```

These are the sessions, with the provider on top:

```
                          hub.example
          ________________/  |   \   \_______________
         /                   |    \                  \
  noc.example      east.example  west.example    rogue.example
    |     \_____________/                              |
    |      lateral peers                               |
    \__________________________________________________/
                       lateral peers
```

noc reaches east directly and over hub, and west only over hub. rogue is the partner that lies.

## Results

<!-- results, written by make report -->

Medians of at least 5 runs in containers, with the lowest and the highest in brackets. All five domains shared one computer (11th Gen Intel(R) Core(TM) i7-11700K @ 3.60GHz, 8 CPUs, 11.7 GiB, Linux 6.18.58.1-microsoft-standard-WSL2, Python 3.14.11, Docker 29.10.2, containerlab 0.83.0). [REPORT.md](REPORT.md) explains every row and says what these numbers do not show.

A partner breaks while noc sends requests:

| ID | What breaks | Failed | Unknown | Good answers again after | Path then | Limit | Within it |
| --- | --- | --- | --- | --- | --- | --- | --- |
| F1 | Agent killed | 0 of 240 | 0 | 0.20 s (0.19 to 0.20) | hub west | 2 failed, 0.5 s | 5 of 5 |
| F2 | Agent frozen | 1 (1 to 2) of 240 | 1 (1 to 2) | 1.26 s (1.25 to 1.31) | hub west | 3 s | 5 of 5 |
| F3 | Gateway killed | 0 of 240 | 0 | 0.13 s | hub west | 2 failed, 0.5 s | 5 of 5 |
| F4 | Gateway frozen | 1 of 240 | 1 | 2.29 s | hub west | 3 s | 5 of 5 |
| F5 | Link between noc and east cut silently | 1 of 240 | 1 | 1.19 s | hub east | 5 failed, 3 s | 5 of 5 |
| N2 | Nothing reaches gw-east, but it can still send | 1 (1 to 2) of 240 | 1 (1 to 2) | 2.30 s (2.30 to 2.35) | hub west | 4 s | 5 of 5 |
| F6 | Drain, then stop the agent | 0 of 240 | 0 | 0.66 s | hub west | 0 failed | 5 of 5 |
| F7 | Agent of a safe capability killed | 0 of 240 | 0 | 0.67 s | hub west | 0 failed | 5 of 5 |
| F8 | Another path between two messages of a task | 2 of 119 | 2 | 1.24 s (1.24 to 1.25) | hub east | none | 5 of 5 |

The agent of a partner dies, with routing and without it. B1 and B2 are emulated:

| ID | What happens | Failed | Good answers again after | Limit | Within it |
| --- | --- | --- | --- | --- | --- |
| B0 | Agent killed, with ABRP | 0 of 900 | 0.19 s (0.19 to 0.20) | 2 failed, 0.5 s | 6 of 6 |
| B1 | Agent killed, with a fixed partner | 838 of 900 | never | 0 answered again | 6 of 6 |
| B2 | Agent killed, with a directory entry kept for 30 s | 531 of 900 | 27.05 s (27.05 to 27.06) | 32 s | 5 of 5 |

A partner lies. How many of 100 requests they answer, or read in H2b, H3 and H3b:

| ID | What rogue does | Nothing checked | Grants | Grants and paths | Leaks, too | Refused as |
| --- | --- | --- | --- | --- | --- | --- |
| H0 | No attack | 0 | 0 | 0 | 0 | nothing |
| H1 | More specific name, own grant | 100 | 0 | 0 | 0 | `grant_unknown_key` |
| H1b | More specific name, a copy of east's grant | 100 | 0 | - | 0 | `origin_mismatch` |
| H2 | Forged path with a copy of east's grant | 100 | 100 | 0 | 0 | `bad_hop_signature` |
| H2c | Forged path that names a key of rogue | - | 100 | - | 0 | `unknown_key` |
| H2b | Real path without the hop of hub | - | 100 | - | 0 | `bad_hop_signature` |
| H3 | Route of a provider told to a peer | 100 | 100 | 100 | 0 | `route_leak` |
| H3b | The same, and it claims that noc is a customer | - | - | 100 | 0 | `direction_mismatch` |

A gateway dies or a link is cut in the middle of changes:

| ID | What happens | Unknown | Settled | Ran twice | Began too late | Refused as too late | Within the limits |
| --- | --- | --- | --- | --- | --- | --- | --- |
| D1-naive | Gateway killed, and everything is tried again | 0 | 0 | 10 | 0 | 0 | 5 of 5 |
| D1 | Gateway killed | 10 | 0 | 0 | 0 | 0 | 5 of 5 |
| D2 | Gateway killed and back after 2 s, and the client asks | 10 | 10 | 0 | 0 | 0 | 5 of 5 |
| D3-no-limit | Link cut for 14 s, and requests have no start limit | 11 (2 to 11) | 0 | 0 | 10 (1 to 10) | 0 | 6 of 6 |
| D3 | Link cut for 14 s | 2 (2 to 3) | 0 | 0 | 0 | 1 (1 to 2) | 6 of 6 |

What it costs:

| ID | All at gw-noc after | Sessions lost | Memory of gw-hub | CPU of gw-hub afterwards | Limit | Within it |
| --- | --- | --- | --- | --- | --- | --- |
| C1 | 0.73 s (0.63 to 0.80) | 0 | 90 MiB (86 to 91) | 5.2 percent of a core (5.1 to 5.6) | 30 s, 0 lost, 0 failed | 5 of 5 |

| ID | Which way | Median | 99th percentile | Within the limits |
| --- | --- | --- | --- | --- |
| C2-straight | Straight to the agent | 3.2 ms (3.1 to 3.2) | 5.2 ms (4.8 to 5.5) | 5 of 5 |
| C2-two | Through two gateways | 6.7 ms (6.7 to 6.8) | 8.4 ms (7.9 to 9.3) | 5 of 5 |
| C2-three | Through three gateways | 8.3 ms (8.3 to 8.4) | 9.7 ms (9.7 to 10.0) | 5 of 5 |

<!-- end of results -->

## Quick start

You need Linux and [uv](https://docs.astral.sh/uv/) 0.14.0. uv installs Python 3.14 by itself. I use Ubuntu 26.04 in WSL2.

Without Docker, every gateway and agent is a process on a loopback address:

```
git clone https://github.com/hanksqt/Agent-Border-Router.git
cd Agent-Border-Router
make setup tools-coredns lab-gen local-up
uv run abr show routes --socket run/local/noc/admin.sock
uv run abr noc send netops.example/change.apply "a change" --config run/local/noc/client.yaml
```

`show routes` lists every way that gw-noc knows, with `*>` in front of the best one. Now kill agent-east while 20 requests per second are on their way, and see how many fail:

```
uv run abr lab scenario F1
make local-down
```

With Docker Engine and [containerlab](https://containerlab.dev) 0.83.0 you get the 12 containers from above and can cut links:

```
make image lab-gen lab-up
docker exec clab-abr-gw-noc python -P -m abr show routes
uv run abr lab scenario F5 --backend clab
make lab-down
```

[docs/runbook.md](docs/runbook.md) has the rest: how to look inside, drain an agent, replace a key. [docs/demo.md](docs/demo.md) is a tour of about 7 minutes with the attacks in it. `make` lists all commands.

## How I checked it

- I wrote a [TLA+ model](tla/README.md) of the route exchange before the code. TLC tries every order of events for up to five domains, with failures and a domain that lies. Five more configurations leave out one check each, and TLC finds the attack or the endless loop that this check stops.
- `tests/property` runs the real routing core through random histories and checks the same properties. `make planted-bugs` puts 8 bugs into copies of the core, and the tests have to find every one.
- [Test vectors](tests/golden/README.md) pin the wire format, and a [Wireshark dissector](wireshark/README.md) in Lua reads it with code of its own.
- The official A2A conformance kit runs through three domains, and every test that passes without ABRP also passes with it. [docs/interop.md](docs/interop.md) has the numbers.
- Every number in the results comes from the run records of `make scenarios`. `make report` writes them, and I never type one.

## Related work

- [Nexus](https://arxiv.org/abs/2610.05709) is the closest, and it came first. Its routers exchange agent routes with a list of the routers that passed them on, and they only take routes from peers that were approved before. The paper doesn't look at an approved peer that lies. ABRP is for companies that don't trust each other, so most of it is about lies.
- [draft-dunbar-dmsc-gw-scenarios-gap-analysis](https://datatracker.ietf.org/doc/draft-dunbar-dmsc-gw-scenarios-gap-analysis/) says that a protocol between agent gateways is missing, and [draft-wang-agent-gateway-interconnect-usecase-req](https://datatracker.ietf.org/doc/draft-wang-agent-gateway-interconnect-usecase-req/) lists what such gateways need. Neither defines one.
- [draft-feng-nmrg-ain-architecture](https://datatracker.ietf.org/doc/draft-feng-nmrg-ain-architecture/) names BGP inspired routing between agent domains and leaves convergence and loops open.
- [draft-cui-semantic-routing-ai-agent-communication](https://datatracker.ietf.org/doc/draft-cui-semantic-routing-ai-agent-communication/) routes by meaning. Reachability and path computation are not among its goals.
- [DNS-AID](https://datatracker.ietf.org/doc/draft-mozleywilliams-dawn-dnsaid/) publishes in DNS where the agents of a domain are. ABRP finds its neighbors that way. Which of two providers to use, and whether one is alive, is not something DNS can say.

## Limits

- It is an experiment and not ready for production.
- Gateways on the way read every request, and they could change it. You have to trust your providers.
- Two neighboring domains that lie together can hide a leak.
- A route that was withdrawn can be sent again for up to 60 seconds, its lifetime.
- There is one gateway per domain. If it dies, that domain is cut off.
- A task stays with its agent. If gateways announce only another provider for that capability, the task cannot be reached, although its agent is alive.
- Nobody has written a second implementation, so the protocol text has only been tested against my own code.
- All numbers come from one computer. Real companies are farther apart, and their clocks differ more.

[Section 24 of the protocol](docs/protocol.md#24-security-considerations) has the whole list of threats, with what is left of each.

## The protocol

[docs/protocol.md](docs/protocol.md) describes ABRP version 1. The same text is written as an Internet-Draft in [draft/](draft/draft-shih-agent-border-routing-00.md), and `make draft` builds it. It is experimental and has not been submitted to the IETF.

[PROJECT_SPEC.md](PROJECT_SPEC.md) is the plan I built this from, phase by phase. [docs/decisions.md](docs/decisions.md) says what I changed on the way and why.

MIT license.
