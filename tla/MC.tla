--------------------------------- MODULE MC ---------------------------------
(* The topologies for the configuration files, and how a counterexample is *)
(* printed.                                                                *)
EXTENDS AbrpRoutes

(* The lab of Section 4.3: hub is everybody's provider, noc has two peers *)
LabOrder == <<"east", "hub", "noc", "rogue", "west">>
LabProviders == {<<"hub", "east">>, <<"hub", "noc">>, <<"hub", "rogue">>, <<"hub", "west">>}
LabPeers == {<<"east", "noc">>, <<"noc", "rogue">>}
LabOrigins == {"east", "west"}

(* Without rogue *)
HonestOrder == <<"east", "hub", "noc", "west">>
HonestProviders == {<<"hub", "east">>, <<"hub", "noc">>, <<"hub", "west">>}
HonestPeers == {<<"east", "noc">>}

(* Without west *)
AttackOrder == <<"east", "hub", "noc", "rogue">>
AttackProviders == {<<"hub", "east">>, <<"hub", "noc">>, <<"hub", "rogue">>}
AttackOrigins == {"east"}

(* A triangle with a tail. The agent is on one corner, the tail on another *)
FlatOrder == <<"a", "b", "c", "tail">>
FlatPeers == {<<"a", "b">>, <<"a", "c">>, <<"b", "c">>, <<"c", "tail">>}
FlatOrigins == {"a"}
Nothing == {}

Story == [
    dead |-> {o \in Origins : ~up[o]},
    cut |-> {s \in Sessions : ~link[s]},
    travelling |-> [w \in {w \in Ways : busy[w]} |-> Names(sent[w])],
    best |-> [d \in {d \in Honest : Best(d) # None} |-> Names(Best(d))],
    fooled |-> {Names(Best(d)) : d \in {d \in Honest : Via(d) = Rogue}}
]
=============================================================================
