# Phase 3 plan: sessions

Goal: two gateways keep an authenticated session alive, notice within the hold time when the other side is gone, and survive nonsense from the other side.
Spec: `PROJECT_SPEC.md`, Phase 3 in Section 6, with Sections 2.7, 3.3 to 3.8, 3.11, 3.12 and 3.17.
Constraints: `abr.session.fsm` has no sockets, no asyncio and no clock of its own. `abr.session.manager` is the only module that opens ABRP sockets. The routing core is a stub in the tests.
Acceptance: `make check-p3` prints `check-p3: PASS (15/15)`, and `make check-all` passes.

Design: every event (a message, a closed connection, a timer, an operator) goes into the state machine, which returns a list of actions. The manager carries them out at once, without waiting for anything. One timer per neighbor follows `deadline()`. So a keepalive depends only on the time since the last message that was sent, and never on what the write loop is doing.

Review focus:
1. The tasks of an old connection must not reach the state machine after a new connection has started.
2. A neighbor that is refused at any point (certificate, ALPN, OPEN) is not dialed again at full speed.
3. Two new connections of the same neighbor at the same time.
4. An error in our own code while a message is handled ends the session and is logged. It must not leave a session that looks alive.
5. A client that opens a TCP connection and says nothing.

### Task 1: Event log
Files: create `src/abr/events.py`, test `tests/unit/test_events.py`
Produces: `EventLog(domain, stream, clock)`, `write(ev, **fields)`
Tests: one JSON object per line with `t`, `ev`, `domain`, flushed at once.
Verify: `uv run pytest -q tests/unit/test_events.py`
Commit: `phase3: add the event log`

### Task 2: State machine
Files: create `src/abr/session/{__init__,fsm}.py`, test `tests/unit/test_fsm.py`
Consumes: message types, `WireError`, `UnusableRoute`
Produces: `SessionConfig`, `State`, `SessionFsm(config, clock, jitter)` with `connected`, `received`, `closed`, `tick`, `shut`, `open`, `replaced`, `sending`, `sent`, `accepts`, `deadline`, and the actions `Dial`, `Send`, `Close`, `Reset`, `SessionUp`, `SessionDown`, `Deliver`
Tests: one per row T1 to T23, named after the row, with a fake clock.
Verify: `uv run pytest -q tests/unit/test_fsm.py`
Commit: `phase3: add the session state machine`

### Task 3: Session manager
Files: create `src/abr/session/manager.py`, `tests/sessions.py`, test `tests/local/test_session.py`
Consumes: `SessionFsm`, `abr.pki`, codec, `EventLog`
Produces: `ManagerConfig`, `Core` (what the routing core offers), `SessionManager(config, core, events)` with `run`, `shut`, `open`
Tests: up, role, domain, framing, one bad route, replace, two replacements at once, shut and open, a silent TCP client, an error inside the core.
Verify: `uv run pytest -q -m local tests/local/test_session.py`
Commit: `phase3: add the session manager`

### Task 4: TLS identity
Files: test `tests/local/test_tls.py`
Tests: other CA, no certificate, wrong name, wrong ALPN on each side, unknown domain, a neighbor that should not dial, backoff after a refusal that looks like an open connection.
Verify: `uv run pytest -q -m local tests/local/test_tls.py`
Commit: `phase3: test who may speak at all`

### Task 5: Timers
Files: test `tests/local/test_timers.py`, `tests/local/frozen.py`
Tests: a frozen neighbor process, 200 wake-ups per second with nothing to send, a neighbor that stops reading.
Verify: `uv run pytest -q -m local tests/local/test_timers.py`
Commit: `phase3: test the timers with real processes`

### Task 6: Captured session
Files: change `src/abr/pki.py` (key log, lab only), create `scripts/capture-golden.sh`, `tests/golden/abrp-tls.pcapng`, `tests/dissector/test_tls.py`, change both READMEs
Tests: the key log is refused without `ABR_LAB=1`. TShark decodes all four message types out of TLS.
Verify: `make test-dissector`
Commit: `phase3: add a captured TLS session with its keys`

### Task 7: Phase check
Files: create `src/abr/checks/p3.py`
Verify: `make check-p3`, then `make check-all`
Commit: `phase3: add the phase check`
