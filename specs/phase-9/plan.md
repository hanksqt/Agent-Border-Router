# Phase 9 plan: attacks and defenses

Goal: every attack of Section 4.16 works while the defense against it is off, and fails when it is on, with 100 requests each and a run record for all of them.
Spec: `PROJECT_SPEC.md`, Phase 9 in Section 6, with Sections 2.3 to 2.5, 3.13, 3.15, 3.19, 3.22, 4.8, 4.11 to 4.13, 4.16, 7.6, 7.7, 8.1, 8.2.
Constraints: the pins of Section 5.3, no new dependencies. Nothing in `abr.core`, `abr.session` or `abr.dataplane` knows about attacks. The attack tool needs `ABR_LAB=1` in the environment and `lab.attacker: true` in the file. Tests and CI need no Docker. Results come from `runs/`.
Acceptance: `make check-p9` prints `check-p9: PASS (12/12)`, `make scenarios BACKEND=clab GROUP=attacks` passes, and `make check-all` stays green.

Two shapes for the attack tool:
(a) as Section 4.16 has it: an object next to the gateway writes forged messages straight to the sessions. It has to remember who heard what, send every lie again each 20 s, notice new sessions, take a lie back in the end, and catch the requests before the forwarder sees them.
(b) the attacker is a gateway with another routing core and another forwarder, two subclasses in `abr.lab.attacks`. The core decides in one method what a neighbor hears, and the subclass gives another answer there. The rest (own hop, signature, refresh, new sessions, withdrawal) is the normal code.
(b), because it is a third of the code and keeps the normal modules free of attacks. The gateway picks the classes when its file has a `lab` section.

The attack is one more switch of the `lab` section, next to `mode`. So there is one way in, `POST /lab`, and one way back, `abr reload`, which makes a gateway follow its file again. `heal` uses that for all five.

Scenarios stay flat. `H1` is ABRP as it is. `H1-off`, `H1-origin` and `H1-path` are the same attack while gw-noc checks nothing, only the grants, or everything but leaks. YAML merges keep them short.

Review focus:
1. The attack tool outside the lab, or in a gateway that is not marked as an attacker: refused at the start and at run time.
2. Ctrl-C in the middle of an attack. The next run must not begin with a gateway that still lies or checks nothing.
3. An attack that never reached gw-noc looks like a defense that works. Every run with a defense has to show the refusal with its reason.
4. gw-rogue has not probed its agent yet, so it has no digest for the card.
5. A switch with a typing error, or a value of the wrong kind, at run time.

### Task 1: Lab switches at run time
Files: modify `src/abr/__init__.py`, `src/abr/config.py`, `src/abr/pki.py`, `src/abr/gateway.py`, `src/abr/admin.py`, `src/abr/cli.py`, `src/abr/lab/gen.py`, `src/abr/lab/backend.py`, `src/abr/lab/clab.py`, `src/abr/ask.py`, `lab/lab.yaml`, tests, the spec (4.8, 4.11 to 4.13, 4.16)
Produces: `Lab` with `imports`, `longest_match_everywhere`, `attacker`, `attack`; `Gateway.lab()`, `Gateway.switch(changes)`; `GET /lab`, `POST /lab`; `abr switch [NAME=VALUE]...`, `abr attack KIND`; `attackers` in `lab.yaml`; `heal` resets all switches
Tests: refused without `ABR_LAB=1`, without a `lab` section, without `attacker`. `attacker` cannot be switched on. A new mode judges the stored routes again, `reload` brings the old one back. A wrong name or value changes nothing.
Verify: `uv run pytest -q tests/unit/test_config.py tests/unit/test_cli.py tests/unit/test_lab_data.py && uv run pytest -q -m local tests/local/test_admin.py`
Commit: `phase9: lab switches at run time`

### Task 2: The core that lies
Files: create `src/abr/lab/attacks.py`, `tests/unit/test_attacks.py`; modify `src/abr/gateway.py`
Produces: `attacks.Core(lab, config, keys, clock, events)` for H0 to H4
Tests: H1, H1b, H2, H2b, H2c, H3 and H3b against gw-noc in mode off, origin, path without and path with the leak check: taken or refused, and why. A lie lives longer than 60 s, reaches a new session, and is taken back in the end. Without an attack the core does what the normal one does. H4 ends when the lifetime is over.
Verify: `uv run pytest -q tests/unit/test_attacks.py`
Commit: `phase9: a routing core that lies`

### Task 3: The forwarder that steals
Files: modify `src/abr/lab/attacks.py`, `src/abr/gateway.py`, `tests/stage.py`, `tests/unit/test_attacks.py`
Produces: `attacks.Forwarder(lab, ...)`, the event `seen`
Tests: a request for east's name ends at agent-rogue (H2), a leaked one goes on to hub (H3), hub looks again with `longest_match_everywhere` and not without it (H5), a changed card has another digest (H7), every request on the WAN side is counted while an attack is on. Without an attack all of this is `NO_ROUTE` as before.
Verify: `uv run pytest -q tests/unit/test_attacks.py`
Commit: `phase9: a forwarder that steals`

### Task 4: Attack scenarios
Files: modify `src/abr/lab/backend.py`, `src/abr/lab/scenarios.py`, `lab/scenarios.yaml`, `tests/unit/test_metrics.py`, `tests/unit/test_backend.py`; create `tests/local/test_attacks.py`; the spec (4.15, 7.6, 7.7, 8.1)
Produces: `abr lab fault H1` and the others, `fault_first`, `switches` and `shut` in a scenario, the metrics `seen` and `refused`, the group `attacks`, H1, H2, H3 and H5 in `ci`
Tests: the new metrics and words on records written by hand. The limits of Section 8.1. A run of H1 with and without the defense in a real lab, a run that ends in the middle of an attack, a lie that never arrives.
Verify: `uv run pytest -q tests/unit/test_metrics.py && uv run pytest -q -m local tests/local/test_attacks.py && make scenarios BACKEND=local GROUP=attacks`
Commit: `phase9: attack scenarios`

### Task 5: Demo, captures and the phase check
Files: create `docs/demo.md`, `src/abr/checks/p9.py`; modify `docs/decisions.md`, `docs/runbook.md`, the spec (Phase 9)
Tests: `make check-p9` itself, and that it fails when a defense is missing. H1 and H3 captured and read. Every command of the demo runs as it is written.
Verify: `make check-p9`
Commit: `phase9: demo of the attacks`, `phase9: add the phase check`
