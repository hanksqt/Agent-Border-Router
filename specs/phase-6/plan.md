# Phase 6 plan: forwarding, agents, gateway, command line

Goal: a complete gateway. An unmodified A2A client in one domain works with an unmodified A2A agent in another, and gets a clear answer in every failure.
Spec: `PROJECT_SPEC.md`, Phase 6 in Section 6, with Sections 2.9, 2.10, 3.12, 3.16, 3.19 to 3.22, 4.1, 4.2, 4.10 to 4.13, 5.2.
Constraints: the pins of Section 5.3, no new dependencies. Every httpx client has `trust_env=False`, connects by address and checks TLS by name. No request runs twice and none starts late.
Acceptance: `make check-p6` prints `check-p6: PASS (17/17)`, and `make check-all` stays green.

Design, in five sentences. The first gateway decides who does the work and writes the announced name into the URL and the origin into `ABRP-Origin`, on every request and not only on follow-ups. Every later gateway only looks for the best way to that origin. One small module, `exchange`, sends a request and knows for certain whether anything left the host. Another, `rpc`, reads A2A's JSON. The forwarder holds the rules of Sections 3.19 to 3.21 and nothing else.

Why the origin is on every request: gw-hub can switch from east to west after gw-noc has written down "this context is at east.example". If that request then ends as `OUTCOME_UNKNOWN`, the client asks east, gets an empty list twice, concludes "never done" and sends again, while west did it. With the origin in the request gw-hub answers `NO_ROUTE`, and gw-noc chooses again.

Found before the first line of code, by trying the installed libraries:
1. A2A's parser takes `task_id` as well as `taskId`, and the last one wins. A request with both could show the gateway one task and the agent another. So names that only look like the ones we check are refused, and so are names that appear twice.
2. httpx keeps connections per address. A second name at the same address got a connection that was checked for the first name. So every name gets a pool of its own.
3. httpx's `trace` extension reports the moment before the first octet is written. That is where the start limit is checked, and it separates "certainly not done" from "unknown".
4. `asyncio.timeout(None)` with `reschedule()` ends a waiting request from outside, and does the `uncancel()` itself.

Review focus:
1. An unknown attempt at a safe capability followed by "no route" must end as `OUTCOME_UNKNOWN`, never as "nothing was done".
2. An agent that answers with one of our own error codes. It has done something, so nobody may try again.
3. Two requests with the same new context id at the same moment, one fails for certain and one does not. The entry must stay.
4. One client uses the same context id for two capabilities. Both must be found again.
5. A route changes between the card and the request.

### Task 1: Errors, and what a gateway reads in A2A messages
Files: create `src/abr/dataplane/__init__.py`, `src/abr/dataplane/errors.py`, `src/abr/dataplane/rpc.py`, `tests/unit/test_errors.py`, `tests/unit/test_rpc.py`
Produces: `Code` (the 7 codes of 3.20 and the A2A and JSON-RPC codes a gateway answers itself), `Failed(code, why, answer=None)`, `jsonrpc_error(id, code, message, **metadata) -> dict`; `read_call(body) -> Call(id, method, task, context, references)`, `read_answer(body) -> dict`, `ids(result) -> list of (kind, id)`
Tests: every code of the table with its ErrorInfo, and the same shape as the SDK for A2A's own codes. The six methods and where each keeps its ids. Push configs, extended card, unknown methods. Look-alike names, names that appear twice, wrong types, deep nesting, other encodings.
Verify: `uv run pytest -q tests/unit/test_errors.py tests/unit/test_rpc.py`
Commit: `phase6: read A2A requests and answer in A2A's way`

### Task 2: The memory of tasks and contexts
Files: create `src/abr/dataplane/owners.py`, `tests/unit/test_owners.py`
Produces: `Owners(file, size=10_000)`, `remember(kind, id, who, origin, name) -> Owner`, `find(kind, id) -> Mapping[Capability, Owner]`, `forget(kind, id, name)`, `full`
Tests: survives a restart, also after a write that broke off. Oldest first. Nobody can take over an id. One context under two names. Mode 0600. A write that fails raises. The file does not grow without end.
Verify: `uv run pytest -q tests/unit/test_owners.py`
Commit: `phase6: remember who owns a task`

### Task 3: One request to the next hop
Files: create `src/abr/transport.py`, `src/abr/dataplane/exchange.py`, `tests/hops.py`, `tests/unit/test_exchange.py`
Produces: `ByAddress(addresses, context, source)`, an httpx transport; `Wire(client)` with `send(method, url, headers, content, late) -> Exchange` and `gone(host)`; `Exchange.read()`, `Exchange.events()`; `NotSent`, `TooLate`, `Lost`
Tests, against real TLS servers on loopback: refused, handshake that hangs, wrong name, wrong name at an address with an open connection, silent, broken off before and in the middle of an answer, declared down before and after sending, too late, an answer of more than 10 MiB, events cut at every octet, a stream that breaks inside an event.
Verify: `uv run pytest -q tests/unit/test_exchange.py`
Commit: `phase6: send a request and know what became of it`

### Task 4: The forwarder at every gateway
Files: create `src/abr/dataplane/forward.py`, `src/abr/dataplane/cards.py`, `src/abr/dataplane/listeners.py`, `tests/unit/test_forward.py`, `tests/unit/test_cards.py`; modify `src/abr/core/rib.py` (`Best.origin`, `catalog`), the spec (3.19, 3.21, 4.2, 5.2), `docs/decisions.md`
Consumes: tasks 1 to 3, `RoutingCore`
Produces: `Forwarder.handle(request, side)`, `Forwarder.card(request, side)`, `gone(host)`; `client_card(raw, capability, base_url)`; `lan_app`, `wan_app`, `serve(app, socket, context)`
Tests: one per row of the table in 3.20, one per rule of 3.19, 3.21 and 3.22, on both sides, with real routing cores and fake next hops. The five points of the review focus.
Verify: `uv run pytest -q tests/unit/test_forward.py tests/unit/test_cards.py`
Commit: `phase6: forward requests`, in several commits

### Task 5: The lab agent and the agent monitor
Files: create `src/abr/agent/__init__.py`, `src/abr/agent/server.py`, `src/abr/health.py`, `tests/unit/test_health.py`, `tests/local/test_agent.py`
Produces: `run(config)` of the agent, `AgentMonitor(agent, on_up, on_down)` with `run()`, `failed_now()`, `up`, `card`
Tests: 1 success at the start, 3 failures down, 3 successes up again, a changed card, `failed_now`. The agent with the real SDK client: unary, stream, approval, `work=`, execution log written first.
Verify: `uv run pytest -q tests/unit/test_health.py && uv run pytest -q -m local tests/local/test_agent.py`
Commit: `phase6: a lab agent and its monitor`

### Task 6: Configuration and the whole gateway
Files: create `src/abr/config.py`, `src/abr/gateway.py`, `tests/unit/test_config.py`, `tests/lab.py`; modify `src/abr/cli.py`, `src/abr/session/manager.py`
Produces: `load(path) -> GatewayConfig`, `Gateway(config, events)` with `run()`, `abr gateway`, `abr agent`
Tests: every key of 4.11, unknown keys, missing files, `lab` without `ABR_LAB=1`. A gateway as a real process that starts, serves and ends on SIGTERM.
Verify: `uv run pytest -q tests/unit/test_config.py`
Commit: `phase6: one gateway from one file`

### Task 7: Admin API and the operator's commands
Files: create `src/abr/admin.py`, `tests/local/test_admin.py`; modify `src/abr/cli.py`, `src/abr/core/rib.py`, `src/abr/session/manager.py`
Produces: the API of 4.12 without `/lab`, `abr show`, `abr drain`, `abr undrain`, `abr neighbor`, `abr reload`
Tests: what the CLI prints is what the API says. Drain with a request under way. Reload of a list, of a trust file, of a broken file, of something that needs a restart. Mode 0600.
Verify: `uv run pytest -q -m local tests/local/test_admin.py`
Commit: `phase6: show and steer a running gateway`

### Task 8: The NOC client
Files: create `src/abr/noc/__init__.py`, `src/abr/noc/client.py`, `tests/unit/test_noc_client.py`; modify `src/abr/cli.py`
Produces: `NocClient(config)` with `connect(capability)`, `send(capability, text)`, `ask(capability, context)`, `abr noc send`, `abr noc ask`
Tests: the five steps after an unknown outcome with a clock that can be moved, the send time inside the context id.
Verify: `uv run pytest -q tests/unit/test_noc_client.py`
Commit: `phase6: the client side and the question after an unknown outcome`

### Task 9: Three domains, and the phase check
Files: create `tests/local/test_a2a.py`, `src/abr/checks/p6.py`
Tests: hub, east and noc on loopback with the unmodified SDK on both ends, one test per `a2a.*` line of the check.
Verify: `make check-p6`
Commit: `phase6: add the phase check`
