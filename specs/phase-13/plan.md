# Phase 13 plan: Internet-Draft, README, release

Goal: somebody understands the project in two minutes and can run it in twenty.

Spec: PROJECT_SPEC.md, Phase 13, and Sections 1.3, 1.4, 1.12, 3, 8.2 to 8.5.

Constraints: numbers about results come from `make report` and are never typed. No page has a dash as punctuation or an emoji. The quick start does not mention `plain_lan`, key logs or the attack tool. The draft is built but not submitted. Its author block has no e-mail address until Hank names one. No tag and no release without a yes from Hank.

Review focus:

- Somebody clones the repo and types only what the README says. Every command has to work in that order.
- Somebody changes a timer in the code. A test has to say that both protocol texts are wrong now.
- Somebody builds the draft in a year, or without the Internet. The reference files have to be in the repo.
- Somebody reads only the README. It has to say what ABRP cannot do, and that Nexus came first.
- `make check-all` must not run every phase twice, now that the last check of Phase 13 is all the others.

### Task 1: The protocol as a document of its own

Files: `docs/protocol.md`, `tests/unit/test_documents.py`
Consumes: Section 3 of the spec, the constants and enums of the code, `tests/golden/vectors.json`
Produces: the protocol text without references to phases and to the lab
Tests: every limit, reason, error, notification and field size in the text is the one in the code. The test vectors are complete. Pages have no dashes, and their links lead somewhere.
Verify: `uv run pytest tests/unit/test_documents.py -q`, all pass
Commit: `phase13: the protocol in docs/protocol.md`

### Task 2: The Internet-Draft

Files: `draft/draft-shih-agent-border-routing-00.md`, `draft/.refcache/`, `Makefile` (`draft`)
Consumes: `docs/protocol.md`
Produces: `make draft`, which writes text and HTML into `build/draft/` and works offline
Tests: the same comparison with the code as for `docs/protocol.md`
Verify: `make draft`, no warning and no error, and again without a network
Commit: `phase13: the protocol as an Internet-Draft`

### Task 3: README, demo and changelog

Files: `README.md`, `docs/demo.md`, `docs/runbook.md`, `CHANGELOG.md`, Section 8 of the spec
Consumes: the two generated blocks of the README, which stay where they are
Produces: a README in the order of Section 8.3, all 10 steps of the demo
Tests: the quick start in a fresh clone, every command of the demo in the lab
Verify: `make report` changes nothing, `uv run pytest tests/unit/test_documents.py -q`
Commit: `phase13: README, demo and changelog`

### Task 4: The phase check

Files: `src/abr/checks/p13.py`, `src/abr/checks/__main__.py`, `tests/unit/test_hygiene.py` (no real addresses)
Consumes: `make draft`, `tests/unit/test_documents.py`, `abr.checks.p10.source`
Produces: `make check-p13`, whose last line is all earlier phases, and `make check-all`, which is the same now
Tests: a limit changed in the draft, a broken link, a number changed in the README, a dash: each one is found
Verify: `make check-p13`, expected `check-p13: PASS (8/8)`
Commit: `phase13: add the phase check`

### Task 5: Release

Files: none
Consumes: a green `make check-all`
Produces: the final reviews, then with a yes from Hank the tag `v1.0.0` and a GitHub release
Verify: `gh release view v1.0.0`
