# Phase 4 plan: TLA+ models

Goal: know that the rules of Sections 3.13 to 3.17 are loop free, settle, and keep requests away from a liar, before the routing core is written.
Spec: `PROJECT_SPEC.md`, Phase 4 in Section 6, with Sections 2.5, 2.6, 2.11, 3.13 to 3.17 and 7.2.
Constraints: TLC from the pinned `vendor/tla2tools.jar`, Java with 4 GB. No new dependencies.
Acceptance: `make check-p4` prints `check-p4: PASS (10/10)`. `make tla` runs the 8 quick configurations, also in CI.

Design: a route in the model is a list of hops, and each hop carries the direction its sender claims, like on the wire. The receiver judges only what is in the message, whether its signatures verify, and its own relationship to the sender. So it can never use knowledge a real gateway would not have. One message per direction carries the latest state of the sender.

Review focus:
1. A model in which nobody ever gets a route satisfies every other property. So one more property says that every domain that may have a route has one once things are quiet.
2. Each check of the model has to matter: without it, some configuration must fail.
3. TLC's exit code alone is not enough. A run that breaks another property than the expected one is a failure.
4. Counterexamples must be the same on every run, or the check would compare against a moving target.

### Task 1: Route exchange without a liar
Files: create `tla/AbrpRoutes.tla`, `tla/MC.tla`, `tla/{honest,flat,flat_noloop}.cfg`
Tests: `honest` and `flat` hold with `Converges`, `flat_noloop` breaks `LoopFreePaths`. Temporary bugs make `honest` fail.
Verify: `java -cp vendor/tla2tools.jar tlc2.TLC -config honest.cfg MC` in `tla/`
Commit: `phase4: model route exchange, honest and flat`

### Task 2: A domain that lies
Files: create `tla/{attack,rogue,rogue_off,rogue_origin,rogue_noleak}.cfg`
Tests: `attack` and `rogue` hold, the other three break `NoTrafficToRogue` with the paths of Section 7.2.
Commit: `phase4: model a domain that lies`

### Task 3: Preferences that never settle
Files: create `tla/PolicyGadget.tla`, `tla/{gadget_bound,gadget_free}.cfg`
Tests: the bound variant settles, the free one runs in circles.
Commit: `phase4: model free and bound preferences`

### Task 4: Wrapper, README, CI and phase check
Files: create `src/abr/checks/p4.py`, `tla/README.md`, change `Makefile`, `.github/workflows/ci.yml`
Verify: `make check-p4`, then `make check-all`
Commit: `phase4: run the models in the phase check and in CI`
