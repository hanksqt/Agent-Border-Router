# Phase 11 plan: ticket brain

Goal: a person writes a sentence and the right capability gets called. The model only picks from a list.
Spec: `PROJECT_SPEC.md`, Phase 11 in Section 6, with Sections 4.12, 4.14, 5.2, 7.1 and items V3 and V4 of Appendix B.
Constraints: the pins of Section 5.3, no new dependencies. Tests and CI need no key and send nothing to the Internet. Nothing in `src/` or `lab/` changes that the runs of Phase 10 depend on (`CODE` in `abr.lab.report`), so those runs still count.
Acceptance: `make check-p11` prints `check-p11: PASS (6/6)`, and `make check-all` stays green.

Two shapes for "anything else counts as none":
(a) `choose(ticket, choices) -> str`, as Section 5.2 had it. Every caller has to compare the answer with the list, and the reason gets lost.
(b) a base class whose `choose` calls the brain and then looks for its answer among the offers. It returns the offer itself or nothing.
(b). A brain cannot skip the check, and a caller never holds a name that nobody has checked.

Two shapes for the fake Claude:
(a) an object with `messages.create` that returns made-up objects.
(b) the real SDK, with a transport that answers instead of the Internet.
(b). It shows what really goes over the wire: the address, the key's header, the tool, and that no sampling parameter is there. It found out at once that SDK 2.x sends the key as `Authorization: Bearer` and no longer as `x-api-key`.

V3 is answered by the documentation of December 2026: Haiku 5.5 supports structured outputs and strict tools. The forced tool stays, because the list is checked in code either way.

Review focus:
1. Ticket 20, or worse. Somebody who writes tickets must not reach anything without a yes from the operator.
2. The key: in the output, the log, an error message or the usage file, and sent to another address because of a variable in the environment.
3. A refusal that comes after a complete tool call, and an answer that ends at the token limit.
4. A script without a terminal. No answer to the question is a no.
5. An evaluation in which some calls failed. That is no result, and it must not look like one.

### Task 1: The brains
Files: create `src/abr/noc/brain.py`, `lab/catalog.yaml`, `tests/data/tickets.yaml`, `tests/unit/test_brain.py`; modify the spec (4.14, 5.2, Phase 11, Appendix B)
Produces: `Offer(name, description, safe)`, `Choice(offer or None, reason)`, `offered(http, known) -> list[Offer]`, `ScriptedBrain()`, `ClaudeBrain(key, usage)`, both with `choose(ticket, offers) -> Choice`; `read_key()`
Tests: the data equals the tables of Section 4.14. The stand-in gets exactly the 13 tickets right that the table names. Without a route there is no offer, and the longest name with a route says what is safe. The request to Claude, field by field. The marker lines differ every time. Names that are not on offer, refusals, a refusal after a complete choice, the token limit, input of the wrong shape and API errors all give none. One usage line per answer. No variable in the environment sends the key elsewhere.
Verify: `uv run pytest -q tests/unit/test_brain.py`
Commit: `phase11: a brain that picks from a list`

### Task 2: abr noc ticket
Files: modify `src/abr/cli.py`, `tests/unit/test_brain.py`; create `tests/local/test_ticket.py`; modify the spec (4.12), `docs/runbook.md`
Produces: `abr noc ticket TEXT [--brain scripted|claude] [--yes]`
Tests: ioc.lookup is sent at once. host.isolate waits for a yes, and no, nothing at all and a closed input all mean no. None sends nothing. No key, an empty one and one that others can read end with exit code 2 before anything is sent. The key is in no output, log or file. The reason is one line without control characters. Ticket 12 reaches agent-hub in the whole lab.
Verify: `uv run pytest -q tests/unit/test_brain.py tests/unit/test_noc_client.py && uv run pytest -q -m local tests/local/test_ticket.py`
Commit: `phase11: a ticket becomes a request`

### Task 3: The evaluation and the phase check
Files: create `src/abr/checks/p11.py`; modify `Makefile`, `tests/unit/test_brain.py`, `docs/decisions.md`, `docs/runbook.md`, the spec (5.5, Phase 11)
Produces: `make brain-eval`, `make brain-eval BRAIN=claude`, `runs/<time>-brain-claude.json` with every answer, `make check-p11`
Tests: the stand-in is asked once and leaves no file. Claude is asked three times for each ticket, and the file has all answers, the reasons and the price. A failed call means exit code 1 and no file. An evaluation with an older prompt, list or tickets is marked as old.
Verify: `make check-p11`
Commit: `phase11: add the phase check`
