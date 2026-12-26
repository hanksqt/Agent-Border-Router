# Phase 0 plan: preflight, repo, tools

Goal: the laptop is known to be ready, the repo has its rules in place, and the outside tools are in `vendor/` with checked checksums.
Spec: `PROJECT_SPEC.md`, Phase 0 in Section 6, with Sections 5.3 to 5.5, 9.1 and 9.2.
Constraints: versions exactly as in Section 5.3. Check lines exactly as in the phase. `CLAUDE.md` is never tracked. No sudo.
Acceptance: `make check-p0` prints `check-p0: PASS (16/16)`.

Review focus:
1. `make check-all` runs later while our own lab is up. `labs.other` and `subnet` must not fail because of our own lab `abr`.
2. `uv sync --all-groups` and `make setup` leave different sets of packages. Both count as clean.
3. A half finished or tampered download in `vendor/` must be noticed, never unpacked.
4. `make test` must select the tests in `tests/unit` without a marker in each file, otherwise pytest exits with 5.

### Task 1: Python project with a locked dependency set
Files: create `pyproject.toml`, `.python-version`, `uv.lock`, `src/abr/__init__.py`
Consumes: nothing
Produces: package `abr` with `ROOT: Path`, `RUNS: Path`, `LabNotReady(RuntimeError)`
Tests: none, configuration only.
Verify: `uv lock --check` and `uv sync --locked --all-groups --check`, both exit 0
Commit: `phase0: add the Python project with pinned dependencies`

### Task 2: Check harness and Makefile
Files: create `src/abr/checks/{__init__,__main__,report}.py`, `tests/conftest.py`, `tests/unit/test_checks_report.py`, `Makefile`
Consumes: `LabNotReady`
Produces: `run_checks(name, checks) -> int`, `Check`, `python -m abr.checks pN|all`, the Makefile targets `help setup lint test check-p% check-all`
Tests: the report tests of AI-Fabric-Bench: all pass, one fails, INFO not counted, crash counts as FAIL, lab not ready gives exit code 2, no checks is not a pass, one line per check.
Verify: `make lint test`, exit 0
Commit: `phase0: add the check runner from AI-Fabric-Bench and the Makefile`

### Task 3: Outside tools with checksums
Files: create `scripts/fetch-tools.sh`, change `Makefile`
Consumes: nothing
Produces: `scripts/fetch-tools.sh coredns|tla|tck|all`, targets `tools tools-coredns tools-tla tools-tck`, files `vendor/coredns`, `vendor/tla2tools.jar`, `vendor/a2a-tck/`
Tests: a second run downloads nothing, a damaged file is replaced, a wrong checksum stops with an error and leaves nothing behind.
Verify: `make tools-coredns tools-tla` twice, the second run without a download
Commit: `phase0: fetch CoreDNS, TLA+ tools and the A2A kit with checksums`

### Task 4: Preflight check
Files: create `src/abr/checks/p0.py`, test `tests/unit/test_p0.py`
Consumes: `run_checks`, `vendor/`
Produces: `CHECKS` with 16 counted items and the INFO line `skills`
Tests: only the parts with logic: finding a free subnet, port range, other labs than `abr`.
Verify: `make check-p0`, expected `check-p0: PASS (16/16)`
Commit: `phase0: add the preflight check`

### Task 5: Push
Files: none
Verify: `git ls-files | grep -c '^CLAUDE.md$'` prints 0, a fresh clone passes `make setup lint test`
