# Phase 12 plan: interop with outside tools

Goal: two tools that know nothing about ABRP confirm that it does not break the standards around it.
Spec: `PROJECT_SPEC.md`, Phase 12 in Section 6, with Sections 3.19, 4.6, 4.9, 4.16, 5.3, 7.5, 7.8 and item V7 of Appendix B.
Constraints: the pins of Section 5.3. Nothing from the two tools goes into `pyproject.toml`. This phase changes `src/abr/dataplane`, `src/abr/gateway.py`, `src/abr/config.py` and `lab/abr.clab.yml`, so all runs of Phase 10 become old and are made again at the end.
Acceptance: `make check-p12` prints `check-p12: PASS (4/4)`, the CI job `interop` is green, and `make check-all` passes with new runs.

Two shapes for the kit:
(a) `tests/interop` with pytest tests that start the kit, which is itself a pytest run.
(b) the phase check starts the kit and compares its two JUnit files.
(b). The result is a comparison of two runs, and a test around it would only repeat what the check says.

Two shapes for the agent behind gw-east:
(a) the kit's own `main()` with a proxy in front that adds TLS.
(b) its executor in our own listener, with the file of agent-east.
(b). There is no extra program in the way, and only gw-east may ask, as in every other run.

Review focus:
1. `plain_lan` outside the lab, or in a file that somebody copies. It opens the LAN side to everybody.
2. A second name for the same field. The gateway checks who owns a task, so it must never read another id than the agent.
3. A kit that did not run, or an old report file, which would look like a pass.
4. The kit runs downloaded code. It gets its own environment, only wheels, and nothing of ours but an address on loopback.
5. A comparison of two numbers instead of two sets of tests.

### Task 1: A LAN side for clients without a certificate
Files: modify `src/abr/config.py`, `src/abr/gateway.py`, `src/abr/dataplane/listeners.py`, `src/abr/dataplane/rpc.py`, `tests/unit/test_config.py`, `tests/unit/test_forward.py`, `tests/unit/test_rpc.py`, `tests/local/test_admin.py`, `tests/local/test_gateway.py`, the spec (3.19, 4.16)
Produces: the lab switch `plain_lan`, URLs with a slash at the end, A2A's fields under both of their names
Tests: a file with `plain_lan` needs `ABR_LAB=1`, and a gateway takes a change only with a restart. Without TLS the card names an `http` URL, a request arrives, and the WAN side keeps its TLS. A slash at the end does not matter. `context_id` counts as `contextId`, both at once are refused, and so is `taskID`.
Verify: `uv run pytest -q tests/unit/test_config.py tests/unit/test_forward.py tests/unit/test_rpc.py && uv run pytest -q -m local tests/local/test_admin.py tests/local/test_gateway.py`
Commit: `phase12: a LAN side that the conformance kit can use`

### Task 2: The conformance kit
Files: create `scripts/tck-agent.py`, `src/abr/checks/p12.py`, `tests/unit/test_interop.py`; modify `scripts/fetch-tools.sh`, `src/abr/agent/server.py`, `Makefile`, `pyproject.toml`, the spec (5.1, 5.3 to 5.5, 7.1)
Produces: `make tools-tck` with the kit's own Python, `make tck`
Tests: the outcome of every test in a JUnit file, with failures, errors and skips. What passes only directly is found, also when it was skipped or did not run behind the gateways.
Verify: `make tck`, expected `check-tck: PASS (3/3)`
Commit: `phase12: the A2A conformance kit through three domains`

### Task 3: DNS-AID, CI and the phase check
Files: create `scripts/run-dns-aid.py`, `docs/interop.md`; modify `src/abr/checks/p12.py`, `Makefile`, `.github/workflows/ci.yml`, `docs/decisions.md`, the spec (Phase 12, Appendix B)
Produces: `make interop-dns`, `make check-p12`, the CI job `interop`
Verify: `make check-p12`, expected `check-p12: PASS (4/4)`
Commit: `phase12: add the phase check`

### Task 4: An agent that has a limit
Files: modify `src/abr/agent/server.py`, `src/abr/jsonl.py`, `src/abr/dataplane/owners.py`, `tests/unit/test_owners.py`, `tests/local/test_agent.py`, the spec (3.20)
Why: found in Phase 10. After 230 runs agent-east had 32,343 tasks in its file and needed 17 s to start, and the lab waits 15 s.
Tests: a start leaves one line for each task. With room for two tasks the first of three goes, and from then on, also after two restarts, an unknown context id gets an error and no empty list. A known one with a filter that fits nothing still gets an empty list. A task that was interrupted has still failed.
Verify: `uv run pytest -q tests/unit/test_owners.py && uv run pytest -q -m local tests/local/test_agent.py`, and an agent with the file of those 230 runs starts in under 5 s
Commit: `phase12: the lab agent keeps its newest 10,000 tasks`

### Task 5: Lookups that overlap
Files: modify `src/abr/discovery.py`, `tests/unit/test_discovery.py`
Why: found when all local tests ran at the same time. Two lookups for one neighbor both began with an empty memory. So the log had `discovered` twice, and a lookup that failed could not use what the other one had found.
Tests: two lookups at once write one event. One that fails late returns what the other one has found.
Verify: `uv run pytest -q tests/unit/test_discovery.py`
Commit: `phase12: lookups that overlap share what they find`

### Task 6: An answer that is true
Files: modify `src/abr/lab/scenarios.py`, `src/abr/lab/report.py`, `tests/unit/test_metrics.py`, `docs/decisions.md`, the spec (7.6)
Why: found when a local test got "never done" on a busy computer. The answer was right, but nothing in a run compared it with the log of the agent, so a wrong one would have counted as settled.
Tests: "never done" with an execution and "completed" without one do not count. The metrics of all recorded runs stay the same.
Verify: `uv run pytest -q tests/unit/test_metrics.py tests/unit/test_report.py`
Commit: `phase12: an outcome is settled only if the log of the agent agrees`

### Task 7: The last change in src/ and new runs
Files: modify `lab/abr.clab.yml`, `src/abr/__init__.py`, `pyproject.toml`, `uv.lock`, `tests/lab/`, the spec (4.6, 5.4); then `REPORT.md`, `README.md`, `docs/img/baselines.svg` through `make report`
Produces: `abr noc ticket` in noc-ops, version 1.0.0, a lock file without matplotlib, which nothing uses since D88, and 5 runs of every scenario with exactly this code
Tests: a ticket sent from noc-ops reaches its agent.
Verify: `make check-p10 check-p12`, then `make check-all`
Commits: `phase12: the ticket brain in noc-ops, version 1.0.0`, `phase12: report of 5 runs each with the final code`
