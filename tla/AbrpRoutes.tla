----------------------------- MODULE AbrpRoutes -----------------------------
(***************************************************************************)
(* How gateways exchange routes for one capability while agents die,       *)
(* sessions break and one domain lies. Section numbers point to            *)
(* PROJECT_SPEC.md.                                                        *)
(***************************************************************************)
EXTENDS Integers, Sequences, FiniteSets

CONSTANTS
    Order,          \* All domains, sorted by name
    Origins,        \* The domains that have an agent and a grant for it
    Providers,      \* Pairs <<provider, customer>>
    Peers,          \* Pairs of lateral peers, each pair once
    Flat,           \* TRUE: relationships mean nothing, everybody tells everybody
    Rogue,          \* The domain that lies, or "nobody"
    LoopCheck,      \* Checks 2 and 3 of Section 3.13, and rule 1 of Section 3.15
    GrantCheck,     \* Checks 7 to 15
    SignatureCheck, \* Checks 16 to 18
    LeakCheck,      \* Checks 19 and 20
    MaxFlips, MaxCuts, MaxLies

VARIABLES
    up,             \* For each origin: is its agent alive
    link,           \* For each way: is the session up
    sent,           \* For each way: the last route that was sent, or None
    busy,           \* For each way: is that message still travelling
    ok,             \* For each way: do the signatures on the travelling message verify
    rib,            \* For each way: the route the receiver holds, or None
    seen,           \* Every route the rogue received. It can use those signatures again
    flips, cuts, lies

vars == <<up, link, sent, busy, ok, rib, seen, flips, cuts, lies>>

-----------------------------------------------------------------------------
(* Domains and their relationships *)

Domains == {Order[i] : i \in DOMAIN Order}
Honest == Domains \ {Rogue}
Rank(d) == CHOOSE i \in DOMAIN Order : Order[i] = d

Sessions == Providers \union Peers
Ways == Sessions \union {<<s[2], s[1]>> : s \in Sessions}  \* A session has two of them
Neighbors(d) == {n \in Domains : <<n, d>> \in Ways}

Up == 0
Lateral == 1
Down == 2

Direction(a, b) ==  \* What a hop of a says when a tells b
    IF <<b, a>> \in Providers THEN Up ELSE IF <<a, b>> \in Providers THEN Down ELSE Lateral

-----------------------------------------------------------------------------
(* A route is a sequence of hops, the origin first. A hop has a domain and *)
(* the direction this domain claims, as on the wire.                       *)

None == <<>>
Names(path) == [i \in DOMAIN path |-> path[i].domain]
On(path) == {path[i].domain : i \in DOMAIN path}
NoTwice(path) == Cardinality(On(path)) = Len(path)

ValleyFree(path) ==  \* Any number of Up, at most one Lateral, then only Down
    \A i \in 1..(Len(path) - 1) : path[i].direction = Up \/ path[i + 1].direction = Down

-----------------------------------------------------------------------------
(* Choosing the best route, Section 3.14 *)

Preference(d, n) ==
    IF Flat THEN 100
    ELSE CASE Direction(n, d) = Up -> 300
           [] Direction(n, d) = Lateral -> 200
           [] OTHER -> 100

Better(d, m, n) ==  \* d prefers the route of neighbor m to that of n
    LET longer == Len(rib[<<n, d>>]) - Len(rib[<<m, d>>])
        liked == Preference(d, m) - Preference(d, n)
    IN  \/ liked > 0
        \/ liked = 0 /\ longer > 0
        \/ liked = 0 /\ longer = 0 /\ Rank(m) < Rank(n)

Via(d) ==  \* The next hop of d: d itself if its own agent lives, "nowhere" without a route
    IF d \in Origins /\ up[d] THEN d
    ELSE LET from == {n \in Neighbors(d) : rib[<<n, d>>] # None}
         IN  IF from = {} THEN "nowhere"
             ELSE CHOOSE m \in from : \A n \in from \ {m} : Better(d, m, n)

Best(d) == IF Via(d) \in {d, "nowhere"} THEN None ELSE rib[<<Via(d), d>>]

-----------------------------------------------------------------------------
(* What a tells b, Section 3.15 *)

MayTell(a, b) ==
    \/ Flat
    \/ Via(a) = a
    \/ Direction(Via(a), a) = Up
    \/ Direction(a, b) = Down

Export(a, b) ==
    IF Via(a) # "nowhere" /\ MayTell(a, b) /\ ~(LoopCheck /\ b \in On(Best(a)))
    THEN Append(Best(a), [domain |-> a, direction |-> Direction(a, b)])
    ELSE None

-----------------------------------------------------------------------------
(* What b accepts from a, Section 3.13. It knows the message, whether the  *)
(* signatures verify, and its own relationship to a. Nothing else.         *)

Accepts(a, b, path, verified) ==
    /\ path # None
    /\ path[Len(path)].domain = a
    /\ LoopCheck => b \notin On(path) /\ NoTwice(path)
    /\ GrantCheck => path[1].domain \in Origins
    /\ SignatureCheck => verified
    /\ LeakCheck => path[Len(path)].direction = Direction(a, b) /\ ValleyFree(path)

-----------------------------------------------------------------------------
(* Steps *)

Init ==
    /\ up = [o \in Origins |-> TRUE]
    /\ link = [w \in Ways |-> TRUE]
    /\ sent = [w \in Ways |-> None]
    /\ busy = [w \in Ways |-> FALSE]
    /\ ok = [w \in Ways |-> TRUE]
    /\ rib = [w \in Ways |-> None]
    /\ seen = {}
    /\ flips = 0 /\ cuts = 0 /\ lies = 0

HasNews(w) == link[w] /\ Export(w[1], w[2]) # sent[w]

Send(w) ==  \* Section 3.17: always the latest state, and only if it changed
    /\ HasNews(w) /\ ~busy[w]
    /\ sent' = [sent EXCEPT ![w] = Export(w[1], w[2])]
    /\ busy' = [busy EXCEPT ![w] = TRUE]
    /\ UNCHANGED <<up, link, ok, rib, seen, flips, cuts, lies>>

Receive(w) ==
    /\ busy[w]
    /\ busy' = [busy EXCEPT ![w] = FALSE]
    /\ ok' = [ok EXCEPT ![w] = TRUE]
    /\ rib' = [rib EXCEPT ![w] = IF Accepts(w[1], w[2], sent[w], ok[w]) THEN sent[w] ELSE None]
    /\ seen' = IF w[2] = Rogue /\ sent[w] # None THEN seen \union {sent[w]} ELSE seen
    /\ UNCHANGED <<up, link, sent, flips, cuts, lies>>

Flip(o) ==  \* An agent dies or comes back
    /\ flips < MaxFlips
    /\ up' = [up EXCEPT ![o] = ~up[o]]
    /\ flips' = flips + 1
    /\ UNCHANGED <<link, sent, busy, ok, rib, seen, cuts, lies>>

Both(s) == {s, <<s[2], s[1]>>}

Cut(s) ==  \* A session ends. Both sides forget all routes of it, also those still travelling
    /\ link[s] /\ cuts < MaxCuts
    /\ link' = [w \in Ways |-> link[w] /\ w \notin Both(s)]
    /\ sent' = [w \in Ways |-> IF w \in Both(s) THEN None ELSE sent[w]]
    /\ rib' = [w \in Ways |-> IF w \in Both(s) THEN None ELSE rib[w]]
    /\ busy' = [w \in Ways |-> busy[w] /\ w \notin Both(s)]
    /\ ok' = [w \in Ways |-> ok[w] \/ w \in Both(s)]
    /\ cuts' = cuts + 1
    /\ UNCHANGED <<up, seen, flips, lies>>

Heal(s) ==
    /\ ~link[s]
    /\ link' = [w \in Ways |-> link[w] \/ w \in Both(s)]
    /\ UNCHANGED <<up, sent, busy, ok, rib, seen, flips, cuts, lies>>

(***************************************************************************)
(* The rogue appends its own hop, which it can sign, to anything. What was *)
(* sent to it carries real signatures. Everything else it has to invent,   *)
(* and then it claims Up for every hop, because after Up any direction is  *)
(* allowed. No other claim would get it further. If signatures are checked *)
(* nothing invented verifies, whatever is in it. Then one route for each   *)
(* origin stands for all of them.                                          *)
(***************************************************************************)
Invented ==
    LET longest == IF SignatureCheck THEN 1 ELSE Cardinality(Honest)
        domains == IF SignatureCheck THEN Origins ELSE Honest
    IN  {[i \in DOMAIN f |-> [domain |-> f[i], direction |-> Up]] :
         f \in UNION {[1..n -> domains] : n \in 0..longest}}

Lie(b) ==
    /\ lies < MaxLies
    /\ link[<<Rogue, b>>] /\ ~busy[<<Rogue, b>>]
    /\ \E before \in seen \union Invented, claim \in {Up, Lateral, Down} :
        /\ before \in Invented \ seen => claim = Direction(Rogue, b)
        /\ sent' = [sent EXCEPT ![<<Rogue, b>>] =
                        Append(before, [domain |-> Rogue, direction |-> claim])]
        /\ ok' = [ok EXCEPT ![<<Rogue, b>>] = before \in seen \union {None}]
    /\ busy' = [busy EXCEPT ![<<Rogue, b>>] = TRUE]
    /\ lies' = lies + 1
    /\ UNCHANGED <<up, link, rib, seen, flips, cuts>>

Next ==
    \/ \E w \in Ways : Send(w) \/ Receive(w)
    \/ \E o \in Origins : Flip(o)
    \/ \E s \in Sessions : Cut(s) \/ Heal(s)
    \/ \E b \in Neighbors(Rogue) : Lie(b)

(* Messages arrive and sessions come back some day. Failures and lies may  *)
(* happen, but nothing makes them.                                         *)
Fairness ==
    /\ \A w \in Ways : WF_vars(Send(w)) /\ WF_vars(Receive(w))
    /\ \A s \in Sessions : WF_vars(Heal(s))

Spec == Init /\ [][Next]_vars /\ Fairness

-----------------------------------------------------------------------------
(* Properties *)

TypeOK ==
    /\ up \in [Origins -> BOOLEAN]
    /\ link \in [Ways -> BOOLEAN] /\ busy \in [Ways -> BOOLEAN] /\ ok \in [Ways -> BOOLEAN]
    /\ \A w \in Ways : link[w] = link[<<w[2], w[1]>>]
    /\ \A w \in Ways : ~link[w] => sent[w] = None /\ rib[w] = None /\ ~busy[w]

LoopFreePaths ==  \* No honest domain uses a path with itself or with any domain twice in it
    \A d \in Honest : d \notin On(Best(d)) /\ NoTwice(Best(d))

AuthorizedOrigin ==  \* With grants checked, every stored route starts at an authorized origin
    GrantCheck => \A w \in Ways : w[2] # Rogue /\ rib[w] # None => rib[w][1].domain \in Origins

NoTrafficToRogue ==  \* No honest domain ever picks the rogue as its next hop
    \A d \in Honest : Via(d) # Rogue

Quiet ==  \* No honest domain has anything to say. The rogue may hold back whatever it likes
    \A w \in Ways : w[1] # Rogue => ~busy[w] /\ ~HasNews(w)

RECURSIVE EndsAtAgent(_, _)
EndsAtAgent(d, steps) ==  \* Where a request goes that starts at d
    \/ Via(d) = d
    \/ Via(d) # "nowhere" /\ steps > 0 /\ EndsAtAgent(Via(d), steps - 1)

QuietDelivers ==  \* When nothing is on its way, following the best routes ends at an agent
    Quiet => \A d \in Honest : Via(d) # "nowhere" => EndsAtAgent(d, Cardinality(Domains))

QuietNoStale ==  \* When nothing is on its way, no route points to a dead agent
    Quiet => \A w \in Ways : w[2] # Rogue /\ rib[w] # None => up[rib[w][1].domain]

RECURSIVE Closure(_, _)
Closure(set, step) ==  \* All domains that can be reached from a set over certain sessions
    LET more == set \union {w[2] : w \in {w \in step : link[w] /\ w[1] \in set}}
    IN  IF more = set THEN set ELSE Closure(more, step)

MayHaveRoute ==  \* Up any number of times, at most one step sideways, then down
    LET alive == {o \in Origins : up[o]}
        toProvider == {w \in Ways : Direction(w[1], w[2]) = Up}
        toPeer == {w \in Ways : Direction(w[1], w[2]) = Lateral}
        toCustomer == {w \in Ways : Direction(w[1], w[2]) = Down}
        top == Closure(alive, toProvider)
        side == top \union {w[2] : w \in {w \in toPeer : link[w] /\ w[1] \in top}}
    IN  IF Flat THEN Closure(alive, Ways) ELSE Closure(side, toCustomer)

QuietReaches ==  \* When nothing is on its way, everybody who may have a route has one
    Quiet => \A d \in Honest : d \in MayHaveRoute => Via(d) # "nowhere"

Converges == <>[]Quiet  \* Once failures stop, the routes settle for good
=============================================================================
