# Results

`make report` writes this file, the chart and the results in the README from the records of scenario runs. Nobody types a number into them.

Every scenario ran at least 5 times in containers. A cell is the median of all its runs that count. If they differ, the lowest and the highest follow in brackets. The limits were there before the runs: [lab/scenarios.yaml](lab/scenarios.yaml) has them, and Section 7.6 of [PROJECT_SPEC.md](PROJECT_SPEC.md) says how each number is measured.

## Computer and runs

| What | Which |
| --- | --- |
| Computer | 11th Gen Intel(R) Core(TM) i7-11700K @ 3.60GHz, 8 CPUs, 11.7 GiB of memory |
| Kernel | 6.18.58.1-microsoft-standard-WSL2 |
| Python | 3.14.11 |
| Docker | 29.10.2 |
| containerlab | 0.83.0 |
| Commit | `27657ee`, `977d624`, `deffb14` |
| Runs that count | 322 of 322 |
| First and last run | `20261227T025838.995Z-clab-B1-1`, `20261227T052050.053Z-clab-N3-1` |

## A partner breaks

noc sends 20 requests per second for 12 s to a capability that east and west offer, and the agent works 0.02 s on each. 3 s after the first one, something breaks at east or on the way to it. The clock starts before the command that breaks it, so the times include `docker exec`. "Unknown" means that the agent may have done the work and nobody can say.

| ID | What breaks | Failed | Unknown | Good answers again after | Path then | Limit | Within it |
| --- | --- | --- | --- | --- | --- | --- | --- |
| F1 | Agent killed | 0 of 240 | 0 | 0.19 s (0.19 to 0.20) | hub west | 2 failed, 0.5 s | 7 of 7 |
| F2 | Agent frozen | 1 (1 to 2) of 240 | 1 (1 to 2) | 1.25 s (1.25 to 1.31) | hub west | 3 s | 7 of 7 |
| F3 | Gateway killed | 0 of 240 | 0 | 0.13 s | hub west | 2 failed, 0.5 s | 7 of 7 |
| F4 | Gateway frozen | 1 of 240 | 1 | 2.29 s (2.28 to 2.29) | hub west | 3 s | 7 of 7 |
| F5 | Link between noc and east cut silently | 1 of 240 | 1 | 1.19 s (1.18 to 1.19) | hub east | 5 failed, 3 s | 7 of 7 |
| N2 | Nothing reaches gw-east, but it can still send | 1 (1 to 2) of 240 | 1 (1 to 2) | 2.30 s (2.30 to 2.35) | hub west | 4 s | 7 of 7 |
| F6 | Drain, then stop the agent | 0 of 240 | 0 | 0.66 s | hub west | 0 failed | 7 of 7 |
| F7 | Agent of a safe capability killed | 0 of 240 | 0 | 0.67 s | hub west | 0 failed | 7 of 7 |
| F8 | Another path between two messages of a task | 2 of 119 | 2 | 1.24 s (1.24 to 1.25) | hub east | none | 7 of 7 |

- In F6 and F7 the agent works 0.5 s on each request. What F7 asks for may be done twice, so gw-noc asked another provider when it got no answer, for 10 requests.
- F8 begins 10 tasks per second, and each has a second message 2 s after the first. Tasks that began before the cut stay with agent-east, now over hub: it answered 19 second messages, and agent-west 0.

Nothing breaks, but the line is bad for 60 s. N1 has 20 requests per second and N3 has 4:

| ID | What is bad | Failed | Sessions lost | Median request takes longer by | Limit | Within it |
| --- | --- | --- | --- | --- | --- | --- |
| N1 | 10 ms more per direction | 0 of 1,260 | 0 | 20 ms | 0 failed, 0 lost, 0.06 s longer | 7 of 7 |
| N3 | 20 percent loss at noc and east | 0 (0 to 1) of 252 | 0 (0 to 1) | 1 ms (0 to 2) | none | 7 of 7 |

The same faults while nobody asks for anything. Only probes and keepalives can notice them:

| ID | What breaks | Route changed after | Limit | Within it |
| --- | --- | --- | --- | --- |
| F1-idle | Agent killed, no requests | 2.65 s (2.29 to 3.06) | 3.5 s | 5 of 5 |
| F2-idle | Agent frozen, no requests | 3.52 s (3.43 to 3.61) | 4.5 s | 5 of 5 |
| F3-idle | Gateway killed, no requests | 0.09 s | 0.5 s | 5 of 5 |
| F4-idle | Gateway frozen, no requests | 2.97 s (2.96 to 3.04) | 3.5 s | 5 of 5 |
| F5-idle | Link between noc and east cut silently, no requests | 3.03 s (2.08 to 3.06) | 3.5 s | 5 of 5 |

## With and without routing

agent-east is killed as in F1, and this time the requests go on for 45 s.

![Failed requests over time](docs/img/baselines.svg)

| ID | What happens | Failed | Good answers again after | Limit | Within it |
| --- | --- | --- | --- | --- | --- |
| B0 | Agent killed, with ABRP | 0 of 900 | 0.19 s (0.19 to 0.20) | 2 failed, 0.5 s | 6 of 6 |
| B1 | Agent killed, with a fixed partner | 838 of 900 | never | 0 answered again | 6 of 6 |
| B2 | Agent killed, with a directory entry kept for 30 s | 531 of 900 | 27.05 s (27.05 to 27.06) | 32 s | 5 of 5 |

B1 and B2 are emulated, they are no measurements of a product. The gateways are the same, but all ABRP sessions are closed, and gw-noc gets the next hop from somewhere else. B1 stands for a fixed URL. B2 stands for a directory whose operator takes the dead provider out 1 s after the fault. gw-noc reads it with the first request, 3 s before the fault, and keeps the answer for 30 s, so the outage depends on how old that answer is. A client that tries the second provider of the list by itself would do better than B2.

## A partner lies

rogue is a partner of noc and hub, and wants the requests of noc. Each run has 100 of them. The numbers say how many agent-rogue answered, and for H2b, H3 and H3b how many gw-rogue read on their way to the right agent. From column to column gw-noc checks more, and the last one is ABRP as it is. I did not run what has a dash.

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

| ID | Question | Answer | Within the limits |
| --- | --- | --- | --- |
| H4 | hub keeps to itself that a route is gone. How long does noc believe in it? | 56.34 s (56.00 to 56.57), limit 62 s | 5 of 5 |
| H5 | hub checks nothing and believes rogue. How many requests does rogue get? | 0. If hub chooses again as an IP router does, 100 | 10 of 10 |
| H6 | noc checks no signature, but takes only names of rogue from rogue. How many requests does H1 get? | 0, `policy_denied` | 5 of 5 |
| H7 | hub changes the card of the agent on its way. How many requests are sent? | 0, `CARD_DIGEST_MISMATCH` | 5 of 5 |

## Never twice, never late

In D1 and D2 gw-east is killed while agent-east works 0.5 s on each change. In D3 the link between noc and east is cut for 14 s, at 40 requests per second.

| ID | What happens | Unknown | Settled | Ran twice | Began too late | Refused as too late | Within the limits |
| --- | --- | --- | --- | --- | --- | --- | --- |
| D1-naive | Gateway killed, and everything is tried again | 0 | 0 | 10 | 0 | 0 | 5 of 5 |
| D1 | Gateway killed | 10 | 0 | 0 | 0 | 0 | 5 of 5 |
| D2 | Gateway killed and back after 2 s, and the client asks | 10 | 10 | 0 | 0 | 0 | 5 of 5 |
| D3-no-limit | Link cut for 14 s, and requests have no start limit | 11 (2 to 11) | 0 | 0 | 10 (1 to 10) | 0 | 6 of 6 |
| D3 | Link cut for 14 s | 2 (2 to 3) | 0 | 0 | 0 | 1 (1 to 2) | 6 of 6 |

- D1-naive: gw-noc had no answer and sent the change again, so agent-west did what agent-east had already begun.
- D2: gw-east is back after 2 s, and the client asks through it what became of the changes. An answer only counts as settled if the log of the agent says the same.
- D3-no-limit: when the link came back, TCP delivered requests that the client had long given up. The last one began 26.6 s (26.4 to 26.6) after it was sent.
- D3 and D3-no-limit: how many outcomes are unknown depends on how many connections to gw-east were open when the link was cut. A new connection does not get through, so nothing was sent on it, and gw-noc tries hub.
- In the other 304 runs with changes, 0 ran twice and 0 began too late.

## What it costs

east and west announce 1,000 more capabilities at the same moment:

| ID | All at gw-noc after | Sessions lost | Memory of gw-hub | CPU of gw-hub afterwards | Limit | Within it |
| --- | --- | --- | --- | --- | --- | --- |
| C1 | 0.73 s (0.63 to 0.80) | 0 | 90 MiB (86 to 91) | 5.2 percent of a core (5.1 to 5.6) | 30 s, 0 lost, 0 failed | 5 of 5 |

300 requests that need no work, 20 per second:

| ID | Which way | Median | 99th percentile | Within the limits |
| --- | --- | --- | --- | --- |
| C2-straight | Straight to the agent | 3.2 ms (3.1 to 3.2) | 5.2 ms (4.8 to 5.5) | 5 of 5 |
| C2-two | Through two gateways | 6.7 ms (6.7 to 6.8) | 8.4 ms (7.9 to 9.3) | 5 of 5 |
| C2-three | Through three gateways | 8.3 ms (8.3 to 8.4) | 9.7 ms (9.7 to 10.0) | 5 of 5 |

## What these numbers do not say

- Everything ran on one computer, with one kernel and one clock. Real domains are farther apart, and their clocks differ.
- Every domain has one gateway. If gw-noc dies, nobody takes over.
- The agents only wait for a given time. A real one is slower, and its answers are longer.
- rogue does what Section 4.16 of the specification describes. Another attacker may know something better, and Section 3.24 lists what ABRP does not stop.
- The numbers are for this load. I did not look for the load at which a gateway gives up.
