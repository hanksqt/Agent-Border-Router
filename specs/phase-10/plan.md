# Phase 10 plan: baselines, double execution, scale, report

Goal: the numbers of ABRP next to the numbers of doing it without ABRP, 5 runs of every scenario in containers, and a report that a program writes from the run records.
Spec: `PROJECT_SPEC.md`, Phase 10 in Section 6, with Sections 3.20, 4.11 to 4.13, 4.16, 5.2, 7.6, 7.7, 8.1, 8.3.
Constraints: the pins of Section 5.3, no new dependencies, so the chart is an SVG written by hand. Nothing in `abr.core`, `abr.session` or `abr.dataplane` knows about baselines. All switches need `ABR_LAB=1`. Tests and CI need no Docker. Results come from `runs/`. No code changes toward a number.
Acceptance: `make check-p10` prints `check-p10: PASS (11/11)`, and `make check-all` stays green.

Two shapes for C1 and C2, which are measurements without a fault:
(a) two commands of their own, each with its way to run, to repeat, to write down and to judge.
(b) ordinary scenarios. C1 is a fault that announces 1,000 names while requests go on, C2 is a load and no fault.
(b), because `abr lab scenario`, the run records, the limits, the repetition and the report then work for them as they are.

Two shapes for "5 valid runs of the current code":
(a) `check-p10` runs every scenario once more. That is 16 minutes, and one run says less than the five that are there.
(b) `check-p10` judges the records in `runs/`. A record names its commit, and git says whether anything has changed since that can change a number.
(b). It refuses records of other code, of a changed working tree, and scenarios with fewer than 5 runs. All runs of the current code that count are in the report, also those that miss a limit, so nobody can repeat a run until it looks good.

Review focus:
1. A baseline that gets help from ABRP. All sessions are closed, and the table of the other gateways only knows the way to the domain that gw-noc has chosen.
2. A baseline that is worse than it has to be. It gets the four attempts of the first gateway, and the directory is corrected 1 s after the fault.
3. Runs that are left out: which, how many and why has to be in the report.
4. A run that is healed in the middle. What happens afterwards must not count as the effect of the fault.
5. Ctrl-C during a baseline: the next run must not begin with closed sessions or a fixed next hop.

### Task 1: Baselines inside the gateway
Files: create `src/abr/lab/baselines.py`, `tests/unit/test_baselines.py`; modify `src/abr/config.py`, `src/abr/gateway.py`, `src/abr/lab/gen.py`, `tests/unit/test_config.py`, `tests/unit/test_lab_data.py`, the spec (4.11, 4.16, 5.2)
Produces: the switches `next_hop_source`, `providers`, `directory_ttl`, `naive_retry`, `no_start_limit` and `extra`; `baselines.Core` and `baselines.Forwarder`, subclasses of the attack tool; `max_routes` of the lab above 1,000
Tests: with `static` every request goes to the first provider, also after it has failed four times. With `directory` a new list counts only when the old one is `directory_ttl` seconds old. Both reach west through hub without any session, and gw-east never helps. `naive_retry` asks a second agent after an unknown outcome, and without it nobody does. `no_start_limit` drops the limit of the client too. `extra` announces that many names below each capability whose grant allows one label more, `reload` takes them back, and gw-noc accepts them.
Verify: `uv run pytest -q tests/unit/test_baselines.py tests/unit/test_config.py tests/unit/test_lab_data.py`
Commit: `phase10: baselines inside the gateway`

### Task 2: A client that asks, and one without gateways
Files: modify `src/abr/noc/client.py`, `src/abr/noc/load.py`, `src/abr/cli.py`, `src/abr/lab/gen.py`, their tests, the spec (4.12, 4.13, 5.2)
Produces: `abr noc load --ask` and the field `settled`, `abr noc load --straight`, the file `straight.yaml` next to every gateway with an agent
Tests: an unknown outcome is asked for and ends as the state of its task, as "never done" for an empty list, or as nothing if the question fails or the task still runs. Known outcomes are not asked for. With `--straight` a request reaches an agent without `/cap`.
Verify: `uv run pytest -q tests/unit && uv run pytest -q -m local tests/local/test_noc.py`
Commit: `phase10: the client asks what became of a request`

### Task 3: Scenarios for baselines, cost and idle detection
Files: modify `src/abr/lab/scenarios.py`, `src/abr/lab/backend.py`, `src/abr/lab/clab.py`, `lab/scenarios.yaml`, `tests/unit/test_metrics.py`, `tests/unit/test_backend.py`, `tests/local/test_scenarios.py`, the spec (4.13, 4.15, 7.6, 7.7)
Produces: in a scenario `heal_after`, `ask`, `straight`, `watch`, and `rate: 0` for no load; the faults `none`, `B2` and `C1`; `Backend.usage(role)`; the metrics `recovered`, `settled`, `unsettled`, `delay`, `too_late`, `learned`, `converged`, `cpu`, `memory`, `median`, `p99`; the group `baselines`, F1 to F5 without load in `faults`, D1 and D2 in `ci`
Tests: every new metric and its words on records written by hand. A default limit of 0 gives way to `at_least`. Short runs of B1, B2, D2, C1, C2 and one without load in the local lab.
Verify: `uv run pytest -q tests/unit/test_metrics.py && uv run pytest -q -m local tests/local/test_scenarios.py && make scenarios BACKEND=local GROUP=baselines`
Commit: `phase10: scenarios for baselines, cost and idle detection`

### Task 4: The report
Files: create `src/abr/lab/report.py`, `tests/unit/test_report.py`; modify `src/abr/cli.py`, `Makefile`, `README.md`, the spec (4.12, 5.2, 7.6)
Produces: `abr lab report`, which writes `REPORT.md`, `docs/img/baselines.svg` and the part of the README between two marker comments; `abr lab report --check`, which writes nothing and says what differs; `make report`
Tests: made-up records with known medians. Runs that do not count, of other code or of a changed working tree are left out and counted. Fewer than 5 runs is an error that names the scenario. A run that missed a limit is in the table and marked. The README outside the markers stays as it is, and a README without markers is an error. The same records give the same files.
Verify: `uv run pytest -q tests/unit/test_report.py`
Commit: `phase10: a report made from run records`

### Task 5: The phase check, 5 runs of everything, the numbers
Files: create `src/abr/checks/p10.py`, `REPORT.md`, `docs/img/baselines.svg`; modify `README.md`, `docs/decisions.md`, `docs/runbook.md`, the spec (Phase 10, 8.1)
Tests: `make check-p10` itself, and that it fails for a number changed by hand, a missing run, and a baseline that suddenly works.
Verify: `make check-p10`
Commit: `phase10: add the phase check`, `phase10: report of 5 runs each`
