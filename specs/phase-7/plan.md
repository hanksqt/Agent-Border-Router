# Phase 7 plan: local lab, DNS, first failures, CI

Goal: all five domains run as plain processes, find each other through DNS, and survive the first failures with measured numbers. CI repeats that on every push without Docker.
Spec: `PROJECT_SPEC.md`, Phase 7 in Section 6, with Sections 2.8, 3.23, 4.4 to 4.13, 4.15, 5.2, 5.5, 7.6 to 7.8, 8.1.
Constraints: the pins of Section 5.3, no new dependencies. Only processes that this lab started are ever stopped. Results come from `runs/`. No private key, address of this machine or host name leaves `run/`.
Acceptance: `make check-p7` prints `check-p7: PASS (15/15)`, `make check-all` stays green, and the CI job `local-lab` is green.

Design, in six sentences. A gateway asks DNS before every dial and again when an answer gets old, and requests only read what is already known, so a dead DNS server never slows one down. One generator turns `lab/lab.yaml` into the files of both labs, and the two differ only in addresses and folders. A backend knows how to start, signal and ask one role; everything else (up, health, faults, heal, collect) is written once above that, because Phase 8 needs the same with containers. The runner is a plain sequence without threads: the load generator is a process of its own that writes one line per request, and the first line tells the runner when the load began. Metrics are one pure function over the records of a run, so they can be tested by hand made records and computed again later. Scenarios, their parameters and their limits are data in `lab/scenarios.yaml`.

Two shapes for "who asks DNS for the data plane": (a) look up inside the request, with a cache; (b) look up beside the requests, one small loop per neighbor. With (a) every request during a DNS outage waits 2 s as soon as the cache is old. So (b), and a request waits only if nothing at all is known yet.

Found before the first line of code, by trying the installed tools:
1. CoreDNS 1.15.0 serves the zone of Section 4.9 as it is, and dnspython returns `key65402` as raw octets in `value`.
2. A DNS server that does not run costs the full time limit, because asyncio does not report the refused UDP port. So `up` waits for CoreDNS before it starts a gateway.
3. `resolver.timeout` is 2 s by default, as long as our whole limit. One lost packet would be a failed lookup. With 0.5 s there are more tries within the same limit.
4. `os.kill(pid, 0)` succeeds for a dead child nobody waited for, and a pid can belong to somebody else later. `/proc/<pid>/cmdline` answers both.
5. An agent that was frozen does what it had already received as soon as it goes on. So a run has to collect after the heal, or a change that ran twice would not be seen.

Review focus:
1. The lab command dies halfway, or runs twice. Nothing may be left behind, and nothing foreign may be stopped.
2. A DNS answer with a missing parameter, two gateways, a mandatory key we do not know, or an address of somebody else.
3. A run that looks good because the load was late, the lab was broken before, or the clock jumped.
4. A request that never got an answer because the load generator itself died.
5. Certificates and grants of yesterday.

### Task 1: Discovery
Files: create `src/abr/discovery.py`, `tests/unit/test_discovery.py`, `tests/local/test_discovery.py`; modify `src/abr/config.py`, `src/abr/gateway.py`, `src/abr/transport.py`, `src/abr/noc/client.py`, the spec (3.23, 4.11, 4.13), `docs/decisions.md`
Produces: `Endpoints(session, data, ttl)`, `Discovery(ask, events)` with `find(domain)`, `data(domain)`, `watch(domain)`; `dns.server`, `dns.port`, `dns.protocol_key` in `gateway.yaml`; `ByAddress(find)` with an async `find`
Tests: the two records of 3.23 in both orders, more records than two, missing port, address, protocol or ALPN, an unknown mandatory key. Last known answer after a failure. A silent server ends after 2 s. A lost packet does not. Real CoreDNS: both sides of a session find each other, a wrong answer ends in a TLS name error, a neighbor that moves is found again.
Verify: `uv run pytest -q tests/unit/test_discovery.py tests/unit/test_config.py && uv run pytest -q -m local tests/local/test_discovery.py`
Commit: `phase7: find neighbors through DNS`

### Task 2: The lab as data, and the generator
Files: create `lab/lab.yaml`, `lab/abr.clab.yml`, `src/abr/lab/__init__.py`, `src/abr/lab/gen.py`, `tests/unit/test_lab_data.py`; modify `src/abr/cli.py`, `Makefile`, the spec (4.7, 4.8)
Produces: `LabData`, `generate(file, run)`, `check(file, run)`; `abr lab gen`, `make lab-gen`
Tests: the two files agree on 12 nodes, 11 links and 22 addresses. A circle of providers, a capability without a namespace key, an unknown domain, two relationships for one pair. Every generated file loads. Grants and certificates hold what 4.8 says, rogue's false grant is refused by our own check. Certificates with less than a day left, expired grants and a changed `lab.yaml` are noticed.
Verify: `uv run pytest -q tests/unit/test_lab_data.py`
Commit: `phase7: generate both labs from one file`

### Task 3: The local lab
Files: create `src/abr/__main__.py`, `src/abr/ask.py`, `src/abr/lab/backend.py`, `tests/local/test_lab.py`; modify `src/abr/cli.py`, `Makefile`, `pyproject.toml`
Produces: `Backend` with `up`, `down`, `start`, `signal`, `fault`, `heal`, `admin`, `missing`, `collect`; `LocalBackend`; `abr lab up`, `down`, `status`, `fault`, `heal`
Tests: up, 12 session ends, exactly the four routes of 4.5, down, nothing left. `up` and `down` twice. A frozen and a killed role, then `heal`. `down` with a frozen process. A pid file that names somebody else's process. A role that cannot start is named with its last words.
Verify: `uv run pytest -q -m local tests/local/test_lab.py`
Commit: `phase7: five domains as processes`

### Task 4: The load generator
Files: create `src/abr/noc/load.py`, `tests/unit/test_load.py`; modify `src/abr/noc/client.py`, `src/abr/cli.py`
Produces: `load(noc, capability, plan, write)`, `error_name(error)`, `abr noc load`
Tests: fixed send times although answers are slow or never come, one id per message, one line per message with who answered or the name of the error, two messages of one task with a pause.
Verify: `uv run pytest -q tests/unit/test_load.py tests/unit/test_noc_client.py`
Commit: `phase7: send requests at fixed times`

### Task 5: Metrics and scenarios
Files: create `lab/scenarios.yaml`, `src/abr/lab/scenarios.py`, `tests/unit/test_metrics.py`, `tests/local/test_scenarios.py`; modify `src/abr/cli.py`, `Makefile`, the spec (4.13, 7.6, Phase 7 step 5)
Produces: `measure(...)`, `Runner(backend, runs)` with `run(scenario, number)`; `abr lab scenario`, `make scenarios`
Tests: every metric of 7.6 on records written by hand, the reasons that make a run invalid, limits. One short run against the real lab with its four files, and one that is invalid because a session dropped.
Verify: `uv run pytest -q tests/unit/test_metrics.py && uv run pytest -q -m local tests/local/test_scenarios.py`
Commit: `phase7: run scenarios and measure them`

### Task 6: CI and the phase check
Files: modify `.github/workflows/ci.yml`; create `src/abr/checks/p7.py`
Tests: `make check-p7` itself, and that it fails when a limit is broken.
Verify: `make check-p7`
Commit: `phase7: repeat the failures in CI`, `phase7: add the phase check`
