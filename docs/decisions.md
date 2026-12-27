# Decisions

Section numbers point to `PROJECT_SPEC.md`.

## Made while planning

| ID | Decision | Main alternative | Reason |
|---|---|---|---|
| D1 | Path vector | Link state, DHT, or a central controller | Organizations do not share their inner topology and have no common operator. The path itself is what gets signed and checked |
| D2 | A new small protocol | A new address family in BGP | BGP needs AS numbers and routers that know the family. A clean protocol is easier to read, to model and to dissect. Message types, error codes and RIB names stay BGP's |
| D3 | Domains named by DNS names | Numbers or public keys | People can read them, TLS certificates already carry them |
| D4 | TCP with TLS 1.3 | QUIC | One ordered stream is all a routing session needs, and Python's standard library has TLS |
| D5 | The domain whose name sorts first dials | Both dial, then resolve the collision as BGP does | Removes a whole part of the state machine |
| D6 | One route per UPDATE | Several capabilities sharing attributes | Every route has its own grant and signatures, so nothing could be shared |
| D7 | Each signature covers the name of the next domain | Sign only the path so far | Otherwise a route signed for hub could be shown to anyone, and hops could be cut out |
| D8 | The grant travels inside the route (140 bytes) | A separate repository like RPKI | A gateway can judge a route with nothing but local trust anchors |
| D9 | No grant means refused | "NotFound" is accepted, as in RPKI | RPKI arrived when BGP already had two decades of unsigned routes. ABRP starts clean |
| D10 | Preference bands per relationship, operator choice only inside a band | Free LOCAL_PREF | Section 2.6 |
| D11 | Only the first gateway does longest match. Later ones forward by the exact announced name | Longest match at every hop, like IP | A transit that does not validate cannot pull requests to a hijacker [tested]: 0 of 100 stolen against 100 of 100 with IP style lookup. It also keeps each name its own loop free tree |
| D12 | Retry only what certainly was not done | Retry everything | Section 2.10 |
| D13 | "Safe" is said by the origin and signed | The client says it | The provider knows whether its work changes something |
| D14 | Follow-ups name the owning domain in a header, transit gateways remember nothing | Every gateway remembers the next hop per task | My first version did the latter. It lost tasks whenever the path changed. Now a task survives a path change [tested] |
| D15 | An unknown task id is answered with "not found" | Pass it on and let the agent decide | Otherwise a neighbor could probe for other domains' tasks |
| D16 | The capability is part of the URL path | A2A's `tenant` field | Works with every A2A client and is visible in logs |
| D17 | The route carries a digest of the raw agent card | Trust the card as delivered | A transit gateway could otherwise change what the client believes about the agent |
| D18 | Routes live 60 s and are signed again every 20 s | Routes without an end | Limits how long a hidden withdrawal can do damage |
| D19 | Hold time 3 s | 90 s, or a separate BFD session | Keepalives cost 8 bytes per second. BFD would be a second protocol |
| D20 | The gateway probes its own agents | Agents register and send heartbeats | Agents stay unmodified A2A agents |
| D21 | Routing core and session state machine without sockets or clocks | One asyncio program | Every rule can be tested in microseconds with a fake clock |
| D22 | Python | Go or Rust | 1,000 capabilities from two origins cost 1.4 s of CPU for all four gateways together [tested]. Enough for a lab |
| D23 | A router named `inet` in the middle of the lab | A bridge, or the management network | One place to capture, delay and cut traffic between any two domains |
| D24 | Containers sleep, roles are started with `docker exec` | The role is the container's main process | Killing a container's main process removes its links, and `docker start` does not bring them back [tested] |
| D25 | Model in TLA+ and random tests on the code | Only one of them | The model finds design errors, the random tests find coding errors |
| D26 | Claude picks a capability from a list and never a provider | Let the model choose the partner | Choosing the partner is what the signed routes are for |
| D27 | After an unknown outcome the client asks with `ListTasks` and its own context id | An idempotency key, or a new "what happened to this message" call | Plain A2A, so agents and clients stay unmodified [tested] |
| D28 | Every request has a start limit of 10 s | Check whether the caller is still connected | I tried that check first. A gateway that wakes up from a freeze sees the old request before it sees that the caller is gone, and 1 request per freeze still ran [tested] |
| D29 | Baselines run inside the same gateway behind a lab switch | Separate baseline programs | Only the source of the next hop differs, so the comparison is fair |

## Made while building

| ID | Decision | Main alternative | Reason |
|---|---|---|---|
| D30 | `abr.core.reasons` exists from Phase 1 on, with all 20 codes | Build it in Phase 5 | `crypto.grant.check` already returns nine of them |
| D31 | `KeyStore.domain_key` and `KeyStore.anchor` return the key, or the `Reason` why there is none | Return None | "We know no key for this name" and "this is not one of its keys" are two different codes, and the type checker makes every caller handle both |
| D32 | `tests/conftest.py` exists from Phase 0 on | Phase 1 | `make test` selects by marker, and the markers come from this file |
| D33 | Lint rules S603 and S607 are off in `abr.checks`, `abr.lab` and in the tests | Switch them off line by line | These places start fixed tools by name, never anything that came from outside |
| D34 | Work is committed straight to `main` | A feature branch per phase | One person works on the repo, and the phase checks look at CI on `main` |
| D35 | TLS contexts are plain `SSLContext` objects with the strict flag set by hand | `ssl.create_default_context` | The default context writes session keys to the file named in `SSLKEYLOGFILE`. Key logs are allowed only in the lab, with `ABR_LAB=1` |
| D36 | `UnusableRoute` says whether a name was the reason (`bad_name`) | Only the text `why` | The event log keeps `bad_name` and `treat_as_withdraw` apart |
| D37 | The dissector checks names, limits and missing attributes itself | Show the fields and judge nothing | It is the only second decoder. A test feeds both decoders the same broken messages, and they have to agree on every one |
| D38 | The checks give TShark copies of the script and the capture in a temporary folder | Pass the paths in the repo | The AppArmor profile of Ubuntu 26.04 lets TShark read only `/tmp` and its own folder. CI showed it, WSL has no AppArmor |
| D39 | The state machine also gets `replaced()`, `open()`, `accepts()`, `sending()` and `sent()`, and can answer `Dial` | Leave T1, T3, T18, T22 and T23 to the session manager | Every row of 3.11 is then decided in one place without sockets, and tested with a fake clock |
| D40 | The listener takes plain TCP connections and starts TLS on them itself | `asyncio.start_server` with `ssl` | asyncio drops a failed handshake without telling anybody. Then nobody could see in the event log who was refused, or why |
| D41 | The session manager carries out all actions of one event without waiting in between | Wait for the tasks of the old session, then start the new one | Nothing can come between the end of an old session and the start of a new one, so its cleanup cannot delete new routes |
| D42 | With signatures on, the rogue of the TLA+ model invents one path per origin | Let it try every path | Everything it invents is refused in the same way, whatever is in it. Both setups were also run once with every path that names no domain twice, and hold too: 1,507,965 and 5,281,836 states instead of 121,797 and 488,740 |
| D43 | The TLA+ model has a property more, `QuietReaches`, and "quiet" ignores what the rogue holds back | The six properties of Section 7.2 as they were | A model in which nobody accepts any route passes those six. A planted bug (the sender forgets nothing when a session ends) was seen only by the new one |
| D44 | Every TLC run gets its own folder in `tla/states/` | TLC's `-cleanup` | It deletes the files of a run that is still going, and that run then stops with an exception. On disk, because `/tmp` can be in memory |
| D45 | `judge` returns the reason together with the domain at fault | Only the reason | Codes 16 to 18 have to name that domain in the event log, and only the check knows it |
| D46 | A route with a bad domain name in its path also removes the old route of that capability | Ignore the route and keep the old one, as Section 3.18 said | A neighbor could keep a dead route alive by sending broken news about it. That is the rule for every other route that cannot be used |
| D47 | At the end of a random run, every best route is compared with the way a request really goes | Only check that following the best routes reaches a live agent | The first version found planted bug 2 (a lost session without a new choice) in 6 of 757 runs, the first time at seed 103, because an old route often leads to some live agent anyway. Now seed 0 finds it |
| D48 | Once the memory of tasks and contexts has dropped ids for lack of room, `ListTasks` with an unknown context id gets -32001 | Pass it on to the best route | The answer would be an empty list. A client takes two empty lists as "never done" and sends the change again |
| D49 | Task and context ids have at most 256 characters | No limit | A request can be 1 MiB long, so one client could make the gateway remember 10,000 ids of that size |
| D50 | Every request names its origin in `ABRP-Origin` | Only follow-ups, and every gateway takes its own best route of the name | gw-hub can change from east to west after gw-noc has noted "this context is at east". If the outcome is unknown, the client asks east, gets two empty lists and sends the change again, although west did it |
| D51 | A gateway serves a neighbor only along routes that it may announce to that neighbor | Serve every configured neighbor | An export list would only keep a name secret. Whoever guesses the URL could use the agent, and a peer could send its requests through us to our provider |
| D52 | An agent accepts only the certificate of its own gateway | Every certificate of the CA | The gateways keep the tasks of clients apart. Whoever could reach the agent directly could list all of them |
| D53 | `abr reload` also takes new grants and a new `domain_key`, all or nothing, and names the keys that need a restart | Only lists, preferences and trust files, or whatever can be changed one by one | Grants live 24 hours. With a restart for every new one, all sessions of a gateway would end once a day. Section 3.25 changes the signing key while others already know the new one |
| D54 | Agents must know a task before they work on it and after a crash. The lab agent keeps its tasks in a file | The SDK's store in memory | A client takes two empty lists as "never done". An agent that was killed in the middle of a change and started again gave exactly that answer |
| D55 | One loop per neighbor keeps the address for requests fresh, and requests only read it | Ask DNS inside a request, with a cache | A DNS server that does not run costs the whole limit of 2 s. As soon as the cache was old, every request would have paid that, also those with a good route |
| D56 | `gateway.yaml` has no `dns.card_key` | The key, as Section 4.11 had it | A gateway never reads that parameter, so the setting would do nothing. The zone files still carry it for DNS-AID clients |
| D57 | `lab.yaml` lists the namespaces that have a key | Make a key for every namespace that a capability names | Then no capability could ever be without one, and a typing error in a name would quietly create a new owner. With the list, the generator refuses it, as Phase 7 asks |
| D58 | The local lab knows its processes by their whole command line | A file with process IDs for each role | After a crash such a file is out of date, and by then an ID can belong to another program. The command line contains the path of this copy of the repo, so `down` finds everything and stops nothing else |
| D59 | A scenario run heals the lab first and collects the logs afterwards | Collect, then heal, as Phase 7 had it | A frozen agent does what it had received when it goes on. In F2 the change with the unknown outcome was made 9 s after it was sent, once the lab was healed. Collected before that, a second execution would never be seen |
| D60 | A fault scenario names the path that gw-noc has to end up with | Only limits for numbers | If a fault did nothing at all, no request would fail and F6 and F8 would pass |
| D61 | The version is a constant in `abr`, and a test compares it with `pyproject.toml` | Ask the installed package | In the containers only the source code is there and no package, so no gateway could start |
| D62 | What the roles in the containers do comes from the `/proc` of the host. The control group of a process names its container | `docker top` or `docker exec` for every node | The Docker client takes 80 ms and a good part of a core for each call. The runner asks again and again while a failover is measured, and would disturb it |
| D63 | If not all 12 containers run, the lab is deployed again with `--reconfigure` | Start the ones that stopped | After a restart of WSL all containers still exist, but their links are gone (D24) |
| D64 | If no request failed, `reroute` ends with the first request sent after the path changed | The first request sent after `t0`, as Section 7.6 had it | `docker exec` needs 80 ms to kill an agent. A request sent 10 ms after `t0` was still answered by the old agent, and the run claimed a reroute in 0.03 s |
| D65 | The request time in N1 has to grow by at least 15 ms | 20 ms, as Section 8.1 had it | 10 ms per direction make a round trip 20 ms longer, so 20 is what comes out: 19.8 in the first run. The lower limit only has to show that the delay was there |
| D66 | A scenario command starts all roles new before its first run | Use the roles that are running | They could be older than the code whose commit the record names |
| D67 | `make capture` ends every session of gw-noc and lets it begin anew | Only record, or restart gw-noc | TLS 1.3 cannot be decrypted without the handshake, so a file without a new session has no ABRP in it. A restart would also break the requests that are under way |
| D68 | The load generator starts each request when it is due | Start a task for every request at the beginning, and let it wait | 1260 tasks need 18 ms to start, so the first request of N1 left 18 ms late, and 20 is the limit |
| D69 | The attack tool is a second routing core and a second forwarder, two subclasses of the normal ones | An object next to the gateway that writes forged messages into the sessions, as Section 4.16 had it | It would have to remember who heard which lie, send it again every 20 s, notice new sessions and take the lie back in the end. The normal core does all of that. The subclass only gives another answer to the question what a neighbor may hear, and the normal modules do not contain a word about attacks |
| D70 | An attack is one more lab switch, and `abr reload` ends it | Its own part of the admin API with a list of attacks that are going on | There is one way back, which is the file. `abr lab heal` takes it for all five gateways, so nobody has to know what a scenario that was interrupted has left behind |
| D71 | `attacker` needs a restart, unlike the other switches | Let `POST /lab` change it too | Then the line in the file would protect nothing |
| D72 | H3b claims direction 2 for its last hop | Direction 0, as Section 4.16 had it | With 0 the path is 0, 2, 0, and the leak check would refuse it as well. With 2 it is 0, 2, 2, which is a clean path. Only the comparison with our own relationship finds that lie, so this is the attack that check 19 is there for |
| D73 | A run with a defense has to show the refusal and its reason, and `abr lab fault H1` waits until gw-noc has heard the lie | Only count what reaches gw-rogue | If an attack never arrives, gw-rogue gets 0 requests too. gw-rogue also says nothing before its own agent is up, because then nobody could answer the requests |
| D74 | `H1` is ABRP as it is, and `H1-off`, `H1-origin` and `H1-path` are scenarios of their own | One scenario that changes the mode on the way | Every run has one set of parameters in its record, and its name says which |
| D75 | gw-rogue shows a copy of the real card, and its lies carry that digest | The card of agent-rogue | In the first run of H5 with IP style lookup gw-noc refused the card of agent-rogue, because east had signed another digest. That stops a careless thief. A card is public, so a careful one copies it, and then only the exact name keeps the requests away |
| D76 | The baselines are subclasses of the attack tool's core and forwarder | Their own branch in the gateway, or switches in the normal forwarder | A gateway in the lab has one core and one forwarder, whatever the experiment is, and the normal modules still know nothing about the lab. It costs one level more of inheritance |
| D77 | The directory of B2 is the switch `providers` | A file that gw-noc reads, as Phase 10 had it | A file would need a place in both labs and a way back after an interrupted run. The switch has both. What is measured is the age of the copy that the gateway keeps, and that is the same |
| D78 | Without ABRP a transit uses a fixed table: a neighbor directly, everybody else through the own provider | Let it ask its own list too | gw-noc has chosen west, and hub's list could say something else. The table is what a proxy with a default route does, and a gateway cannot help with what it knows from ABRP |
| D79 | In the lab every neighbor may announce 2,000 routes | 1,000 names in total, or two agents with 500 each | C1 is about 1,000 names on top of a lab that works. The normal limit is 1,000, so hub would end the session with 6/1. The default outside the lab stays |
| D80 | For the time without any gateway (C2) gw-east itself asks its agent, with its own certificate | Let the agent answer noc-ops too | An agent answers one name, its gateway. A second way in, only to measure something, would weaken the rule for the whole lab. What is missing in this number is the network between two domains, and on one computer that is little |
| D81 | The 1,000 names of C1 lie below `change.apply`, under the grant that is there | A grant for each of them | Section 3.10 has `max_extra` for this: the owner of a name signs once for everything one label below it. gw-noc still checks the grant and the signed hops of every route |
| D82 | C1 and C2 are scenarios like all others, one with a fault that announces names and one without a fault | Two commands of their own | The runner, the run records, the limits and the repetition work for them as they are |
| D83 | A run may be healed while the requests go on, and `healed` is that moment | End the load first, as in every other scenario | D2 and D3 are about what happens after a gateway or a link is back. The path that comes back with it must not count as an effect of the fault |
| D84 | B0 is F1 again, for 45 s | Compare B1 and B2 with F1 | F1 runs for 12 s. In the chart all three need the same time and the same number of requests |
| D85 | The limits for detection without requests are the timers and half a second more | What I measured and a bit more | A limit that comes from the measurement can only say that nothing has changed |
| D86 | The report counts every run of the code of now, also one that missed a limit | The newest five, or five good ones | Whoever may choose the runs can repeat them until the numbers look good. A run counts or it does not, and what decides is the code, the parameters and whether the lab was healthy, never the result |
| D87 | `REPORT.md` names its first and its last run, and a check takes only the runs between them | All that are in `runs/` | `make check-all` and every demo write more runs. The report would be wrong after each of them |
| D88 | The report writes its chart itself, as SVG text | matplotlib | One picture with three lines needs no new dependency. The same runs give the same file, so a check can compare it. The pin and its group `report` are gone since Phase 12 |
| D89 | `make check-p10` judges the runs in the report and starts none | Run B1 to C2 again in every check | The report needs 5 runs of everything anyway, and that takes more than an hour. A run says which code it belongs to, so an old one cannot pass for a new one |
| D90 | A list as a lab switch is JSON: `'providers=["west.example"]'` | `providers=[west.example]`, as Section 4.15 had it | All other values are JSON or a plain word. A second way to write a list would need a parser of its own |
| D91 | A brain returns one of the offers or nothing, and the base class compares its answer with the list | `choose(ticket, choices) -> str`, as Section 5.2 had it | Then every caller has to compare, and the first one that forgets it sends a ticket to whatever a model wrote |
| D92 | The tests use the real SDK of Anthropic and replace its transport | A made-up client with `messages.create` | It shows what goes over the wire. I first looked for the key in `x-api-key`, and SDK 2.x sends it as `Authorization: Bearer` |
| D93 | The key goes only to `api.anthropic.com`, and a key file that others can read is refused | Let the SDK take its settings from the environment | It reads `ANTHROPIC_BASE_URL` and proxy variables even when it gets the key as an argument. Then a variable decides who sees the key |
| D94 | The evaluation of Claude names a hash over the prompt, the list and the tickets | The commit, like a run of the lab | Every commit would make it old, and asking again costs money. The hash is another one only if one of the three has changed |
| D95 | The forced tool stays | Structured outputs, which Haiku 5.5 supports too | The comparison with the list in code is needed with both, and the forced tool was planned and tested |
| D96 | `make tools` takes `tla2tools.jar` out of a numbered version of the TLA+ editor extension | The release page of TLA+, as Section 5.3 had it, or the older 1.7.4 | The project replaces the jar of its release v1.8.0 after every change, so on December 26 the checksum did not match any more and nobody could have run `make tools`. The extension has the very same file, and a published version of it stays. 1.7.4 does not know `ALIAS`, which prints the counterexamples |
| D97 | `abr.checks.p12` runs the A2A kit and the DNS-AID library itself. There is no `tests/interop`, no marker and no `scripts/run-tck.sh` | pytest tests that start the kit | The kit is a test suite already. What counts is the comparison of two of its runs, test by test |
| D98 | `scripts/tck-agent.py` takes only the executor out of the kit's agent and serves it with our own listener | The kit's `main()` | That one listens on every address, has no TLS and needs gRPC in our environment. With our listener the same agent can take the place of agent-east behind gw-east |
| D99 | The kit gets the newest wheels from before December 26, 2026 (UTC) | Its own `uv.lock` | The lock file has gRPC 1.78.0, which has no wheel for Python 3.15 and would be compiled for minutes, on every CI run |
| D100 | A gateway reads A2A's fields under their JSON names and under their proto names | Refuse `context_id`, as it did until Phase 12 | A2A 1.0.1 wants camelCase, but its SDK reads both names and its conformance kit sends `context_id`. Both at once are still refused, because then nobody knows which one the agent takes |
| D101 | `plain_lan` needs a restart | Change it at any time, as Section 4.16 had it | It decides how a listener is opened. A switch that only the conformance kit needs should not make that harder |
| D102 | noc-ops sees the folder `lab/`, read only | Put the catalog into `src/` | `abr noc ticket` reads `lab/catalog.yaml`. This changes a file that the runs depend on, so it waited for the last code change |
| D103 | The version becomes 1.0.0 before the last runs and not with the tag | Set it in Phase 13 | `src/abr/__init__.py` belongs to the code that every run record names. Changing it afterwards would make all of them old |
| D104 | The lab agent keeps its newest 10,000 tasks. Once it had to drop one, an unknown context id gets an error | Keep every task, as it did until Phase 12 | After 230 runs agent-east had 32,343 tasks in a file with 163,125 lines and needed 17 s to start. The lab waits 15 s, so the next group of scenarios stopped after its first run |
| D105 | An unknown outcome only counts as settled if the execution log of the agent says the same as the agent did | Every final answer counts, as it was until Phase 12 | The goal is that nobody sends a change again that was done. An agent that forgot it would say "never done", and the number of settled outcomes would have looked just as good |
| D106 | Since version 1.0.0 the protocol is in `docs/protocol.md`, and Section 3 of the spec stays what I built from | One text | The spec also talks about phases, tests and the lab, which a reader of the protocol does not need. A unit test compares `docs/protocol.md` and the Internet-Draft with the code, so neither can drift away from it |
| D107 | `make check-all` is the same as `make check-p13` | Every phase, and then Phase 13 on top | The last line of Phase 13 is all other phases. This way none of them runs twice |
| D108 | The quick start fetches only CoreDNS | `make tools` | The TLA+ tools and the conformance kit, which brings its own Python, are not needed to see the lab work |
| D109 | `make draft` never asks the Internet | `kramdown-rfc` as it comes | It fetches a reference again when its file is a week old. A build in CI would depend on the servers of the IETF, and a new version of a cited draft would change the text |
| D110 | README, draft and Section 1.4 say what the paper about Nexus says: routers take routes from peers that were approved, and the code is public | "Only peers of the same domain" and "no code link", as Section 1.4 had it | I looked it up again before I wrote about somebody else's work in public |

## Measured in Phase 8

The lab in containers on my laptop (8 CPUs, 11.7 GiB, WSL2), one run of each scenario at commit `f4b43a8`. The report has five runs of each. 240 requests at 20 per second unless noted, and the agent works 20 ms on each.

| ID | Failed | Of these unknown | Route moved after | First good answer after | Path afterwards |
|---|---|---|---|---|---|
| F1 | 0 | 0 | 0.10 s | 0.20 s | hub west |
| F2 | 2 | 2 | 1.21 s | 1.31 s | hub west |
| F3 | 0 | 0 | 0.09 s | 0.13 s | hub west |
| F4 | 1 | 1 | 2.16 s | 2.29 s | hub west |
| F5 | 1 | 1 | 1.16 s | 1.19 s | hub east |
| F6, work of 0.5 s | 0 | 0 | 0.12 s | 0.66 s | hub west |
| F7, work of 0.5 s | 0, 10 asked again | 0 | 0.10 s | 0.66 s | hub west |
| F8, two messages per task | 2 | 2 | 1.21 s | 1.24 s | hub east |
| N1, 1260 requests | 0 | 0 | did not move | | |
| N2 | 1 | 1 | 2.16 s | 2.30 s | hub west |
| N3, 252 requests | 0 | 0 | moved more than once | | |

- Every time includes `docker exec`, which needs 80 to 100 ms before the fault happens.
- N1 makes a request 20 ms slower at the median, one round trip. No session was lost in a minute.
- N3 is different every time. Three runs lost 0, 2 and 1 sessions, and 0, 15 and 0 of 252 requests.
- `make lab-up` takes 5 s from nothing. The lab is healthy 2.2 to 2.5 s after the first process starts.
- Memory during a load, in MiB: gw-east 74, gw-noc 73, gw-hub 71, agent-west 66, gw-west 63, agent-east 62, agent-hub 58, agent-rogue 56, gw-rogue 53, noc-ops 52, dns 10, inet 1. Together 0.6 GiB.

## Measured in Phase 9

The lab in containers, one run of each scenario at commit `2975269`, 100 requests in 2 seconds. No request failed in H0 to H3b, H5 and H6, so the client never saw an error. The numbers are answers from agent-rogue, or for H2b, H3 and H3b requests that gw-rogue has seen. A dash means that I did not run it.

| ID | Nothing checked | Grants only | Grants and paths | And the leak check | gw-noc says |
|---|---|---|---|---|---|
| H0 | 0 | 0 | 0 | 0 | |
| H1 | 100 | 0 | 0 | 0 | `grant_unknown_key` |
| H1b | 100 | 0 | - | 0 | `origin_mismatch` |
| H2 | 100 | 100 | 0 | 0 | `bad_hop_signature` |
| H2c | - | 100 | - | 0 | `unknown_key` |
| H2b | - | 100 | - | 0 | `bad_hop_signature` |
| H3 | 100 | 100 | 100 | 0 | `route_leak` |
| H3b | - | - | 100 | 0 | `direction_mismatch` |

- H4: gw-hub kept the withdrawal to itself, and the dead route disappeared after 56.7 s. That was 60 s after west had sent it for the last time. 96 of 100 requests failed, 95 of them with `NO_ROUTE` from gw-hub, because agent-west is the only one that does this work.
- H5: gw-hub believed gw-rogue, and still 0 requests went there. When hub looks for the longest name itself, as an IP router does, it is 100 of 100, although gw-noc has refused the route.
- H6: 0 without a single signature check, because the import list for rogue only allows `rogue.example/`.
- H7: `abr noc load` got no card and sent nothing.
- I took one defense out of the code at a time: the leak check, the comparison of directions, hop signatures, grants, card digest, exact names, import lists, the lifetime and the check of `ABR_LAB`. Each time the check of Phase 9 that is there for it failed.
- I recorded H1 and H3 and read them with TShark 4.6.4, not in the Wireshark window. In H1 the grant and the hop have the same key ID. In H3 the hops were sent up, down and lateral.
