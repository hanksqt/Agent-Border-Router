# Phase 2 plan: wire format, signatures, test vectors, dissector

Goal: octets in and out exactly as Section 3 says, proven against fixed vectors and by a second, independent decoder.
Spec: `PROJECT_SPEC.md`, Phase 2 in Section 6, with Sections 3.4 to 3.10, 3.18, 3.27 and 7.4.
Constraints: message and route types are frozen dataclasses. Two error types only: `WireError` ends the session, `UnusableRoute` is treated as withdraw.
Acceptance: `make check-p2` prints `check-p2: PASS (8/8)`, and `make check-all` passes.

Review focus:
1. Flag bits and the reserved octet of ORIGIN that we do not know must reach the next domain unchanged, because the signatures cover them.
2. An unknown attribute without the critical flag is accepted, but it is gone when the route is sent on.
3. A broken name next to valid withdrawals: the withdrawals still count.
4. Codes 16, 17 and 18 run one after the other over the whole path: a missing key at hop 2 is reported before a bad signature at hop 1.
5. The dissector must survive messages that are cut across TCP segments and several messages in one segment.

### Task 1: Messages and codec
Files: create `src/abr/wire/{messages,codec}.py`, `tests/golden/vectors.json`, tests `tests/unit/test_codec.py`, `tests/vectors.py`
Consumes: `Reader`, `lp8`, `Capability`, `check_domain`
Produces: `Open`, `Origin`, `Hop`, `Route`, `Update`, `Notification`, `Keepalive`, `MessageType`, `Role`, `Direction`, `encode`, `decode_header`, `decode_body`, `decode`, `WireError(code, subcode, text)`, `UnusableRoute(capability, withdrawn, why)`
Tests: the seven messages of 3.27 in both directions, every header error, every row of 3.18.
Verify: `uv run pytest -q tests/unit/test_codec.py`
Commit: `phase2: add the message types and the codec with the test vectors`

### Task 2: Signatures on the path
Files: create `src/abr/crypto/path.py`, test `tests/unit/test_path.py`
Consumes: `Route`, `Hop`, `KeyStore.domain_key`
Produces: `base(route)`, `digests(route, target)`, `extend(private, route, me, direction, target)`, `check(route, me, keys) -> tuple[Reason, str] | None`, `is_valley_free(path)`
Tests: base, T(1) and both signatures of 3.27, the ten rows of its last table, order of codes 16 to 18, all direction sequences up to length 4.
Verify: `uv run pytest -q tests/unit/test_path.py`
Commit: `phase2: sign and check the path hop by hop`

### Task 3: Random messages and damaged octets
Files: create `tests/property/test_codec_random.py`
Tests: 500 random messages survive encode and decode, 20,000 damaged inputs raise nothing but the two errors.
Verify: `uv run pytest -q tests/property`
Commit: `phase2: add random tests for the codec`

### Task 4: abr decode
Files: change `src/abr/cli.py`, `tests/unit/test_cli.py`
Produces: `abr decode [HEX or -]`, prints one or more messages field by field, path origin first and labeled so
Verify: `uv run pytest -q tests/unit/test_cli.py`
Commit: `phase2: add abr decode`

### Task 5: Wireshark dissector
Files: create `wireshark/{abrp.lua,README.md}`, `tests/golden/{abrp-clear.pcap,README.md}`, `tests/dissector/test_clear.py`, change `Makefile`, `ci.yml`
Produces: the fields of Section 7.4, target `test-dissector`, CI job `dissector`
Tests: every field of the golden capture equals the vectors, segments cut and joined, damaged messages end in `abrp.malformed`.
Verify: `make test-dissector`
Commit: `phase2: add the Wireshark dissector and its golden capture`

### Task 6: Phase check
Files: create `src/abr/checks/p2.py`
Verify: `make check-p2`, then `make check-all`
Commit: `phase2: add the phase check`
