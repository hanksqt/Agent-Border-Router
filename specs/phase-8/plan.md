# Phase 8 plan: Containerlab, network faults, capture

Goal: the same five domains run as 12 containers with a router between them, and the scenarios of Phase 7 also cut, delay and spoil the network.
Spec: `PROJECT_SPEC.md`, Phase 8 in Section 6, with Sections 4.3 to 4.6, 4.8, 4.12, 4.15, 5.5, 7.4, 7.6, 7.7, 8.1.
Constraints: the pins of Section 5.3, no new dependencies. Processes in the lab are killed, containers never. Tests that need Docker are in `tests/lab` and never run in CI. Results come from `runs/`. Keys and captures stay in ignored folders.
Acceptance: `make check-p8` prints `check-p8: PASS (18/18)` with the lab up, exit code 2 without it, and `make check-all` stays green.

Design, in five sentences. `ClabBackend` is the second subclass of `Backend`, so up, health, faults, heal, collect and the scenario runner stay as they are. The host sees the processes of all containers in its own `/proc`, and their control group names the container, so the state of all roles costs one scan. Everything that has to happen inside a container (signals, admin API, files) goes through `docker exec` or `docker cp`. What a fault leaves on inet counts as a reason why the lab is not healthy, so no run can start with it. New scenarios are data in `lab/scenarios.yaml`, with two new metrics, `lost` and `slower`.

Two shapes for "what does every role do now": (a) `docker exec` or `docker top` for each of ten containers; (b) `/proc` of the host. The Docker client alone takes 80 ms and a good part of a core for every call, and the runner asks again and again while a failover is measured. So (b).

Found before the first line of code, by starting the topology by hand:
1. The kernel has netem, and `delay 10ms` on one interface of inet adds 10 ms to a round trip. That answers V1. The blackhole rules work too.
2. Gateways did not start, because `importlib.metadata` finds no package there: only the source code is mounted.
3. Deploy takes 1.7 s, destroy 0.6 s, and destroy with nothing there is no error.
4. All nodes together use 0.55 GiB.
5. A request takes 27 ms with 20 ms of work, as in the local lab, and all were sent less than 2 ms late.

Review focus:
1. Ctrl-C in the middle of a scenario. A delay on inet or a load generator in noc-ops must not spoil the next run.
2. WSL or Docker was restarted: 12 containers exist and none of them runs.
3. Another copy of the repo has already deployed a lab with this name. It must not be destroyed.
4. `make lab-gen` or `make check-p7` while the containers use the files in `run/`.
5. A role that ends right after `docker exec -d` said that all is well.

### Task 1: The image
Files: create `lab/Dockerfile`, `.dockerignore`; modify `Makefile`, `src/abr/__init__.py`, `src/abr/gateway.py`, `tests/unit/test_hygiene.py`
Produces: `abr-node:0.1`, `make image`, `abr.VERSION`
Tests: `VERSION` is the version in `pyproject.toml`. The image has the pinned versions and no tools for tests.
Verify: `make image && uv run pytest -q tests/unit/test_hygiene.py`
Commit: `phase8: one image for all nodes`

### Task 2: The lab in containers
Files: create `src/abr/lab/clab.py`, `tests/unit/test_clab.py`, `tests/lab/test_topology.py`; modify `src/abr/lab/backend.py`, `src/abr/lab/gen.py`, `src/abr/ask.py`, `src/abr/cli.py`, `src/abr/checks/p7.py`, `Makefile`, the spec (4.12)
Produces: `ClabBackend`, `--backend clab`, `make lab-up`, `make lab-down`, `Backend.stop()`
Tests: without Docker, with a program named docker that answers from a script: no Docker, no image, containers that do not run any more, the lab of another copy, `gen` while the containers run. With the lab: 12 nodes, 11 links that are really connected, forwarding only on inet, what noc-ops and an agent can reach and what not, `up` twice, a killed and a frozen role, a role that cannot start is named with its last words.
Verify: `uv run pytest -q tests/unit/test_clab.py && uv run pytest -q -m lab tests/lab/test_topology.py`
Commit: `phase8: five domains in containers`

### Task 3: Network faults and scenarios
Files: create `tests/lab/test_faults.py`; modify `src/abr/lab/clab.py`, `src/abr/lab/scenarios.py`, `lab/scenarios.yaml`, `tests/unit/test_metrics.py`, the spec (7.6, 8.1), `docs/decisions.md`
Produces: F5, N1, N2, N3, group `faults`, metrics `lost` and `slower`, `show` in a scenario
Tests: each fault does to pings what Section 4.15 says and nothing else, two at once, `heal` removes all, `status` names what is left. The new metrics on records written by hand.
Verify: `uv run pytest -q tests/unit/test_metrics.py && uv run pytest -q -m lab tests/lab/test_faults.py`
Commit: `phase8: cut, delay and spoil links`

### Task 4: Capture
Files: modify `src/abr/lab/clab.py`, `src/abr/lab/gen.py`, `src/abr/cli.py`, `Makefile`, `wireshark/README.md`, the spec (4.12)
Produces: `ClabBackend.capture(seconds, file)`, `abr lab capture`, `make capture DURATION=10`
Tests: a capture of a few seconds has every message type of a new session and a request in clear text, nothing is malformed, no process is left on inet, a session that the operator had shut stays shut.
Verify: `uv run pytest -q -m lab tests/lab/test_capture.py`
Commit: `phase8: capture with the keys inside`

### Task 5: Runbook, numbers and the phase check
Files: create `docs/runbook.md`, `src/abr/checks/p8.py`; modify `docs/decisions.md`, the spec (Phase 8, V1)
Tests: `make check-p8` itself, exit code 2 without a lab, and that it fails when a limit is broken. Every command in the runbook runs as it is written.
Verify: `make check-p8`
Commit: `phase8: runbook`, `phase8: add the phase check`
