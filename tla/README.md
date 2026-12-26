# TLA+ models

Two small models of how ABRP exchanges routes, checked by TLC. I wrote them before the routing code, from the rules in Sections 3.13 to 3.17 of `PROJECT_SPEC.md`.

## Run

You need Java (`default-jre-headless` on Ubuntu) and the pinned `tla2tools.jar`, which `make tools-tla` downloads into `vendor/`.

```
make tla        # the 8 quick models, about 25 seconds on 8 cores
make tla-full   # all 10, about 50 seconds
```

To read a whole counterexample, start TLC yourself:

```
cd tla
java -Xmx4g -cp ../vendor/tla2tools.jar tlc2.TLC -config rogue_origin.cfg MC
```

The two gadget configurations belong to `PolicyGadget` instead of `MC`. TLC leaves its files in `tla/states/`, and `make clean` removes them. Don't use TLC's own `-cleanup` while another run is going: it deletes that run's files too, and the other TLC then stops with an exception.

## What is modeled

`AbrpRoutes.tla` has one capability and four or five domains. `MC.tla` holds the topologies. The big one is the lab: hub is the provider of noc, east, west and rogue, and noc also peers with east and rogue.

A step is one of these: a gateway sends what its neighbor should know now, a message arrives and is checked, an agent dies or comes back, a session breaks, a session comes back, or the rogue lies. A lie is any path that ends with the rogue. Its signatures verify only if somebody really sent the rogue the part before its own hop, because it can sign for itself and for nobody else.

These must hold, whatever order the steps come in:

| Property | Says |
|---|---|
| `LoopFreePaths` | No honest domain uses a path with itself in it, or with any domain twice |
| `AuthorizedOrigin` | With grants checked, every stored route starts at a domain that may offer the capability |
| `NoTrafficToRogue` | No honest domain ever picks the rogue as next hop |
| `QuietDelivers` | Once no honest domain has news left, following the best routes ends at a living agent |
| `QuietNoStale` | At that point no stored route leads to a dead agent |
| `QuietReaches` | At that point everybody who may have a route has one |
| `Converges` | When the failures stop, the routes settle and stay settled |

`QuietReaches` is there because a model in which nobody ever accepts a route passes all the others.

`PolicyGadget.tla` is the classic case where BGP never settles. Three peers sit around one origin, and each prefers the path through the next peer to its own direct one.

## Results

| Configuration | Setup | Result | States |
|---|---|---|---|
| `honest` | noc, east, west, hub. 2 agent changes, 1 broken session | holds, also `Converges` | 43,202 |
| `flat` | A triangle with a tail and no relationships, so only the loop checks help. 3 agent changes, 1 broken session | holds, also `Converges` | 14,888 |
| `attack` | noc, east, hub, rogue. 1 agent change, 1 broken session, 2 lies | holds | 121,797 |
| `rogue` | All five. 1 agent change, 1 lie | holds | 488,740 |
| `gadget_bound` | The gadget with ABRP's preferences and export rule | holds | 1,331 |
| `flat_noloop` | `flat` without the loop checks | breaks `LoopFreePaths` | |
| `rogue_off` | `rogue` without grant and signature checks | breaks `NoTrafficToRogue`, path rogue | |
| `rogue_origin` | `rogue` with grants but without hop signatures | breaks `NoTrafficToRogue`, path east, rogue | |
| `rogue_noleak` | `rogue` with signatures but without the leak check, and 1 broken session | breaks `NoTrafficToRogue`, path east, hub, rogue | |
| `gadget_free` | The gadget with free preferences | breaks `Converges` | |

Each of the five that break leaves out a check, and TLC finds the attack or the endless loop that this check stops.

With signatures on, every path the rogue invents is refused, whatever is in it. So `attack` and `rogue` try one invented path per origin instead of every combination. I also ran both once with every path that names no domain twice (16 for `attack`, 65 for `rogue`). They hold too, with 1,507,965 and 5,281,836 states, but `rogue` alone took 6 and a half minutes.

## One counterexample in plain words

`rogue_origin` checks who may offer a capability, but not who passed the route on. It breaks in two steps:

1. The rogue tells hub: "I can reach the change agent, my path is east, rogue." East never sent it anything.
2. Hub looks at the first domain in the path. That is east, and east does have a grant for this capability, so hub accepts the route. It has no other one yet, so it picks the rogue as next hop, and the next change request goes to the rogue.

With signatures the same lie fails, because east would have had to sign a hop that names the rogue as the next domain. That is the reason for signing every hop.

## What is left out

- Timers, the hold time and route lifetimes.
- More than one capability, and longest match between them.
- More than one message on its way per direction. The real sender also keeps only the latest state.
- Forwarding of requests.
- Two rogues that work together.
- All five domains with a broken session and a lie in the same run. Only `attack` has both, with four domains.
- Every bug in the code.
