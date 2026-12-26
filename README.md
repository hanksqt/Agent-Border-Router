# Agent-Border-Router

A border router for AI agents: it speaks ABRP, a small BGP style protocol, so requests move to another provider when an agent or a link dies, and hijacked, forged or leaked routes are refused.

<!-- headline, written by make report -->

- The agent of a partner dies: 0 of 240 requests fail, and after 0.19 s (0.19 to 0.20) another company answers.
- A partner claims a route that is not theirs: without checks they get 100 of 100 requests, and with signed grants 0.
- A gateway dies while an agent works on changes: 10 of them run twice if everything is sent again, and 0 with ABRP.

![Failed requests over time](docs/img/baselines.svg)

<!-- end of headline -->

## Results

<!-- results, written by make report -->

Medians of at least 5 runs in containers, with the lowest and the highest in brackets. All five domains shared one computer (11th Gen Intel(R) Core(TM) i7-11700K @ 3.60GHz, 8 CPUs, 11.7 GiB, Linux 6.18.58.1-microsoft-standard-WSL2, Python 3.14.11, Docker 29.10.2, containerlab 0.83.0). [REPORT.md](REPORT.md) explains every row and says what these numbers do not show.

A partner breaks while noc sends requests:

| ID | What breaks | Failed | Unknown | Good answers again after | Path then | Limit | Within it |
| --- | --- | --- | --- | --- | --- | --- | --- |
| F1 | Agent killed | 0 of 240 | 0 | 0.19 s (0.19 to 0.20) | hub west | 2 failed, 0.5 s | 5 of 5 |
| F2 | Agent frozen | 2 (1 to 2) of 240 | 2 (1 to 2) | 1.30 s (1.27 to 1.31) | hub west | 3 s | 5 of 5 |
| F3 | Gateway killed | 0 of 240 | 0 | 0.13 s | hub west | 2 failed, 0.5 s | 5 of 5 |
| F4 | Gateway frozen | 1 of 240 | 1 | 2.29 s | hub west | 3 s | 5 of 5 |
| F5 | Link between noc and east cut silently | 1 (1 to 2) of 240 | 1 (1 to 2) | 1.19 s (1.19 to 1.24) | hub east | 5 failed, 3 s | 5 of 5 |
| N2 | Nothing reaches gw-east, but it can still send | 1 of 240 | 1 | 2.30 s | hub west | 4 s | 5 of 5 |
| F6 | Drain, then stop the agent | 0 of 240 | 0 | 0.66 s (0.66 to 0.67) | hub west | 0 failed | 5 of 5 |
| F7 | Agent of a safe capability killed | 0 of 240 | 0 | 0.67 s (0.66 to 0.67) | hub west | 0 failed | 5 of 5 |
| F8 | Another path between two messages of a task | 2 of 119 | 2 | 1.24 s | hub east | none | 5 of 5 |

The agent of a partner dies, with routing and without it. B1 and B2 are emulated:

| ID | What happens | Failed | Good answers again after | Limit | Within it |
| --- | --- | --- | --- | --- | --- |
| B0 | Agent killed, with ABRP | 0 of 900 | 0.19 s (0.18 to 0.22) | 2 failed, 0.5 s | 5 of 5 |
| B1 | Agent killed, with a fixed partner | 838 of 900 | never | 0 answered again | 5 of 5 |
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
| D3-no-limit | Link cut for 14 s, and requests have no start limit | 11 | 0 | 0 | 10 | 0 | 5 of 5 |
| D3 | Link cut for 14 s | 2 | 0 | 0 | 0 | 1 | 5 of 5 |

What it costs:

| ID | All at gw-noc after | Sessions lost | Memory of gw-hub | CPU of gw-hub afterwards | Limit | Within it |
| --- | --- | --- | --- | --- | --- | --- |
| C1 | 0.69 s (0.65 to 0.76) | 0 | 89 MiB (85 to 91) | 5.1 percent of a core (5.0 to 5.3) | 30 s, 0 lost, 0 failed | 5 of 5 |

| ID | Which way | Median | 99th percentile | Within the limits |
| --- | --- | --- | --- | --- |
| C2-straight | Straight to the agent | 3.2 ms (3.1 to 3.3) | 4.8 ms (4.7 to 6.1) | 5 of 5 |
| C2-two | Through two gateways | 6.6 ms (6.5 to 6.7) | 8.2 ms (8.0 to 9.1) | 5 of 5 |
| C2-three | Through three gateways | 8.2 ms (8.2 to 9.1) | 9.6 ms (9.4 to 20.1) | 5 of 5 |

<!-- end of results -->
