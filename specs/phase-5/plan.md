# Phase 5 plan: routing core

Goal: the part that decides, without sockets and without a clock of its own, holding the same properties as the model.
Spec: `PROJECT_SPEC.md`, Phase 5 in Section 6, with Sections 2.2 to 2.6, 3.12 to 3.18, 5.2 and 7.3.
Constraints: `abr.core` imports no sockets, no asyncio and no clock. No new dependencies.
Acceptance: `make check-p5` prints `check-p5: PASS (9/9)`, and `make check-all` stays green.

Design: three tables per Section 2.2. What a neighbor told us keeps refused routes with their reason. The best route per name is chosen again for every name an event touches. What we told a neighbor is compared with what it should know now, at the moment the connection can take data. All time comes from a clock object with `time()` for lifetimes and `monotonic()` for blocks. Python's `time` module is one.

Review focus:
1. Our own clock jumps back. Own routes must still be refreshed, or the neighbors refuse them as `from_future` until the old time has come again.
2. A neighbor sends a broken route for a name it announced before. The old one must not live on.
3. A session ends and comes back while its neighbor is blocked.
4. A route that already has 16 hops can be used, but not passed on.
5. The same events give the same choice in any order of neighbors.

### Task 1: The 20 checks
Files: create `src/abr/core/checks.py`, `tests/network.py`, `tests/unit/test_checks.py`
Produces: `judge(route, neighbor, context) -> (Reason, domain) or None`, `Context(config, keys, now)`, `CoreConfig(domain, private, neighbors, lifetime=60, mode, leak_check)`, `Policy(role, imports, exports, prefer)`, `Mode`, `allows(entries, capability)`
Tests: one route per code, a route with two faults reports the earlier one, for every neighboring pair of checks. The three modes and the leak switch skip exactly their checks. Limits of time, both sides. List entries for all, a namespace, a name. Nothing listed means nothing allowed.
Verify: `uv run pytest -q tests/unit/test_checks.py`
Commit: `phase5: check received routes`

### Task 2: Choosing the best route
Files: create `src/abr/core/rib.py`, `tests/unit/test_decision.py`
Consumes: `judge`, `CoreConfig`, `Policy`
Produces: `RoutingCore(config, keys, clock, events)` with `neighbor_up`, `neighbor_down`, `received`, `unusable`, `local_up`, `local_down`, `best_for`, `best_exact`, `best_to`, and `Best(via, route)`
Tests: local before customer before peer before provider, then length, then name. `prefer` helps inside a band and never beyond it. Refused routes are not used and replace the old one. Longest match, exact match, best route to one origin. The expected routes at noc of Section 4.5, before and after a crash and a cut.
Verify: `uv run pytest -q tests/unit/test_decision.py`
Commit: `phase5: choose the best route`

### Task 3: Telling the neighbors
Files: change `src/abr/core/rib.py`, create `tests/unit/test_export.py`
Produces: `next_update(domain) -> Update or None`, `on_change`
Tests: all 12 cells of the table, no list, a neighbor in the path, 16 hops, our own hop is signed for that neighbor. Ten changes give one message. End-of-RIB once, after the first full table. After a reconnect everything is sent again.
Verify: `uv run pytest -q tests/unit/test_export.py`
Commit: `phase5: tell the neighbors what they should know`

### Task 4: Life of a route
Files: change `src/abr/core/rib.py`, create `tests/unit/test_core.py`
Produces: `tick()`, `block(domain, seconds)`, `reconfigure(config, keys)`
Tests: refresh after 20 s without `best_changed`, also after the clock jumped back. Expiry and its event. A hidden withdrawal is over after 61 s. A block ends after its time. New lists, keys and modes judge every stored route again.
Verify: `uv run pytest -q tests/unit/test_core.py`
Commit: `phase5: refresh, expire, block and judge again`

### Task 5: Random runs and scale
Files: create `tests/property/test_core_random.py`
Tests: Section 7.3 with 300 seeds, 1,500 in the phase check. 1,000 capabilities from two origins.
Verify: `uv run pytest -q tests/property/test_core_random.py`
Commit: `phase5: random runs of joined cores`

### Task 6: Planted bugs
Files: create `scripts/planted-bugs.py`
Tests: each of the 8 bugs of Section 7.3 is found by the test the table names.
Verify: `uv run python scripts/planted-bugs.py`
Commit: `phase5: planted bugs prove the tests`

### Task 7: Phase check
Files: create `src/abr/checks/p5.py`
Verify: `make check-p5`, then `make check-all`
Commit: `phase5: add the phase check`
