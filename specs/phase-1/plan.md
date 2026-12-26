# Phase 1 plan: project, CI, names, keys, grants, certificates

Goal: a locked, linted, typed project with CI, and the parts that decide who is who: names, keys, grants, certificates.
Spec: `PROJECT_SPEC.md`, Phase 1 in Section 6, with Sections 3.2, 3.10, 3.13 (checks 7 to 15), 4.8, 5.1, 5.2 and 7.8.
Constraints: signatures of Section 5.2. No clock inside `crypto.grant`. Private key files are created with mode 0600. No new dependencies.
Acceptance: `make check-p1` prints `check-p1: PASS (10/10)`, and `make check-all` passes.

Review focus:
1. A name with a trailing newline, an upper case letter or a non ASCII letter must be refused, not repaired.
2. A grant cut off at any octet, or with one octet too many, is `grant_malformed` and never an exception.
3. `abr key new` must never overwrite an existing key.
4. A client certificate that OpenSSL alone would accept, but strict checks refuse, must be refused on the server side too.
5. A certificate with two DNS names has no single identity, so `peer_name` returns None.

### Task 1: Decisions, README, CI
Files: create `docs/decisions.md`, `README.md`, `.github/workflows/ci.yml`
Produces: decision table D1 to D29 plus what is decided while building, the `unit` job of Section 7.8
Verify: `git diff --exit-code`, the first push starts a run
Commit: `phase1: add decisions, a first README and the unit job in CI`

### Task 2: Names
Files: create `src/abr/names.py`, test `tests/unit/test_names.py`
Produces: `check_domain(text) -> str`, `Capability(namespace, name)` with `parse`, `covers`, `shorter_names`, `str()`, `NameSyntaxError(ValueError)`
Tests: the table of 3.2, valid and invalid domains and capabilities, all length limits at the limit and one above it.
Verify: `uv run pytest -q tests/unit/test_names.py`
Commit: `phase1: add the name grammar and the covers rule`

### Task 3: Buffer, reasons, keys
Files: create `src/abr/wire/{__init__,buffer}.py`, `src/abr/core/{__init__,reasons}.py`, `src/abr/crypto/{__init__,keys}.py`, tests `tests/unit/{test_buffer,test_keys}.py`
Produces: `Reader`, `lp8`, `Truncated(ValueError)`, `Reason` (20 codes in the order of 3.13), `new_key`, `load_private`, `write_private(path, data)`, `public_bytes`, `key_id`, `KeyStore(domains, anchors)`, `KeyStore.load(domains_file, anchors_file)`, `domain_key(domain, key_id)` and `anchor(namespace, key_id)`, which return the key or the `Reason` why there is none
Tests: the six keys of 3.27, file mode 0600 with umask 0, no overwrite, two keys per name, a third refused.
Verify: `uv run pytest -q tests/unit/test_buffer.py tests/unit/test_keys.py`
Commit: `phase1: add the buffer reader, the reason codes and the key store`

### Task 4: Grants
Files: create `src/abr/crypto/grant.py`, test `tests/unit/test_grant.py`
Consumes: `Reader`, `lp8`, `KeyStore.anchor`, `Reason`, `Capability`
Produces: `Grant`, `issue(private, grant) -> bytes`, `parse(blob) -> Grant`, `check(blob, capability, origin, keys, now) -> Reason | None`
Tests: the 140 octets inside the vector of 3.27, one test per code 7 to 15, order of codes, limits of time and labels, every truncation.
Verify: `uv run pytest -q tests/unit/test_grant.py`
Commit: `phase1: add signed grants and checks 7 to 15`

### Task 5: Certificates and TLS contexts
Files: create `src/abr/pki.py`, test `tests/unit/test_pki.py`
Consumes: `write_private`
Produces: `Authority`, `create_ca(folder)`, `issue_leaf(ca, name, folder)`, `server_context(certificate, key, ca, alpn)`, `client_context(certificate, key, ca, alpn)`, `peer_name(ssl_object) -> str | None`
Tests: handshake in memory, strict on both sides, TLS 1.2 refused, other CA, no certificate, wrong name, missing authority key identifier, two names.
Verify: `uv run pytest -q tests/unit/test_pki.py`
Commit: `phase1: add the lab CA, leaf certificates and strict TLS contexts`

### Task 6: Command line
Files: create `src/abr/cli.py`, test `tests/unit/test_cli.py`, change `pyproject.toml`
Produces: `abr key new FILE`, `abr grant issue`, `abr grant show FILE`
Tests: issue with a key made by `key new`, show it, refuse to overwrite, clear error for a bad name.
Verify: `uv run abr --help`
Commit: `phase1: add abr key new, grant issue and grant show`

### Task 7: Hygiene test and phase check
Files: create `tests/unit/test_hygiene.py`, `src/abr/checks/{common,p1}.py`, change `src/abr/checks/p0.py`
Produces: `CHECKS` with 10 items, `sh`, `find`, `tests_pass(*args)`
Verify: `make check-p1`, then `make check-all`
Commit: `phase1: add the hygiene test and the phase check`
