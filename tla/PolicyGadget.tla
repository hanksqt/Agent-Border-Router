---------------------------- MODULE PolicyGadget ----------------------------
(***************************************************************************)
(* Three lateral peers in a circle, and one origin that is a customer of   *)
(* all three. If each of them may prefer the path through the next one in  *)
(* the circle, the routes never settle (Griffin and Wilfong's bad gadget). *)
(* With the preferences and the export rule of Sections 3.14 and 3.15 they *)
(* do.                                                                     *)
(***************************************************************************)
EXTENDS Integers, Sequences

CONSTANT Free  \* TRUE: everybody prefers as they like. FALSE: ABRP's rules

VARIABLES
    sent,  \* For each way: the last route that was sent, or None
    busy,  \* For each way: is that message still travelling
    rib    \* For each way: the route the receiver holds, or None

vars == <<sent, busy, rib>>

After == [x |-> "y", y |-> "z", z |-> "x"]  \* Who comes next in the circle
Circle == DOMAIN After
Domains == Circle \union {"origin"}
Ways == {w \in Domains \X Circle : w[1] # w[2]}

None == <<>>  \* A route is the sequence of domains it went through, the origin first
On(path) == {path[i] : i \in DOMAIN path}

Permitted(p, path) ==  \* Free: only the direct route and the one through the next peer
    Free => path \in {<<"origin">>, <<"origin", After[p]>>}

Better(p, one, other) ==  \* Free: through the next peer first. ABRP: the customer's direct route
    IF Free THEN Len(one) >= Len(other) ELSE Len(one) <= Len(other)

Best(p) ==
    LET from == {d \in Domains \ {p} : rib[<<d, p>>] # None}
    IN  IF from = {} THEN None
        ELSE rib[<<CHOOSE d \in from :
                       \A e \in from : Better(p, rib[<<d, p>>], rib[<<e, p>>]), p>>]

Export(a, b) ==
    IF a = "origin" THEN <<"origin">>
    ELSE IF /\ Best(a) # None /\ b \notin On(Best(a))
            /\ Free \/ Best(a) = <<"origin">>  \* Peers hear only what came from a customer
         THEN Append(Best(a), a)
         ELSE None

Init ==
    /\ sent = [w \in Ways |-> None]
    /\ busy = [w \in Ways |-> FALSE]
    /\ rib = [w \in Ways |-> None]

HasNews(w) == Export(w[1], w[2]) # sent[w]

Send(w) ==
    /\ HasNews(w) /\ ~busy[w]
    /\ sent' = [sent EXCEPT ![w] = Export(w[1], w[2])]
    /\ busy' = [busy EXCEPT ![w] = TRUE]
    /\ UNCHANGED rib

Receive(w) ==
    /\ busy[w]
    /\ rib' = [rib EXCEPT ![w] = IF Permitted(w[2], sent[w]) THEN sent[w] ELSE None]
    /\ busy' = [busy EXCEPT ![w] = FALSE]
    /\ UNCHANGED sent

Next == \E w \in Ways : Send(w) \/ Receive(w)

Spec == Init /\ [][Next]_vars /\ \A w \in Ways : WF_vars(Send(w)) /\ WF_vars(Receive(w))

Converges == <>[](\A w \in Ways : ~busy[w] /\ ~HasNews(w))
=============================================================================
