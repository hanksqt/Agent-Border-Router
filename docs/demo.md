# Demo

Steps 6 to 9 of the demo in Section 8.2 of `PROJECT_SPEC.md`: a partner turns hostile. They take about 3 minutes. The lab in containers has to run (`make lab-up`), and this shortcut saves typing:

```
abr_on() { node=$1; shift; docker exec clab-abr-$node python -P -m abr "$@"; }
```

rogue.example is a partner of noc. Its agent-rogue does not offer anything until gw-rogue attacks.

## 6. A more specific name

noc asks for `change.apply.srlinux`. Nobody offers exactly that, so gw-noc takes `change.apply`, and agent-east does the work:

```
abr_on noc-ops noc send netops.example/change.apply.srlinux "a change" --config /etc/abr/client.yaml
```

Now gw-noc checks nothing any more, and gw-rogue claims the longer name with a grant that it signed itself:

```
abr_on gw-noc switch mode=off leak_check=false
abr_on gw-rogue attack H1
abr_on gw-noc show routes
abr_on noc-ops noc send netops.example/change.apply.srlinux "a change" --config /etc/abr/client.yaml
```

The longest name wins, so the answer says `done by agent-rogue`. The client could not see it coming, because gw-rogue shows a copy of the card of agent-east. This is what a hijacked prefix does in BGP. With the checks on, the same route is refused:

```
abr_on gw-noc reload
abr_on gw-noc show routes
abr_on noc-ops noc send netops.example/change.apply.srlinux "a change" --config /etc/abr/client.yaml
```

Point at the line with `!` and `grant_unknown_key`. The owner of `netops.example` never signed that grant, and agent-east answers again.

## 7. Checking the origin is not enough

gw-rogue now takes a copy of east's real grant and invents a path that begins at east. In mode `origin` gw-noc checks only the grant:

```
abr_on gw-noc switch mode=origin leak_check=false
abr_on gw-rogue attack H2
abr_on gw-noc show routes
abr_on noc-ops noc send netops.example/change.apply.srlinux "a change" --config /etc/abr/client.yaml
```

The path says `rogue.example east.example`, the grant is good, and agent-rogue answers. RPKI origin validation has the same gap in BGP. The signature of east under its own hop closes it:

```
abr_on gw-noc reload
abr_on gw-noc show routes
```

Now the reason is `bad_hop_signature (east.example)`.

## 8. The leak

This time nothing is forged. gw-rogue passes a real route of its provider hub on to its peer noc. The direct way to east is closed first, because it would be better:

```
abr_on gw-noc neighbor shut east.example
abr_on gw-noc switch leak_check=false
abr_on gw-rogue attack H3
abr_on gw-noc show routes
abr_on noc-ops noc send netops.example/change.apply "a change" --config /etc/abr/client.yaml
docker exec clab-abr-gw-rogue grep '"seen"' /var/log/abr/events.jsonl
```

agent-east did the work, so nobody at noc notices that something is wrong. But gw-rogue has read the request, and the last line of its log says so. With the leak check gw-noc looks at the signed directions, and this path goes down to rogue and then sideways:

```
abr_on gw-noc reload
abr_on gw-noc show routes
```

The reason is `route_leak`, and the best path is `hub.example east.example` again. In the end:

```
uv run abr lab heal --backend clab
```

The same three attacks with 100 requests each, first without and then with the defense:

```
uv run abr lab scenario H1-off H1 H2-origin H2 H3-path H3 --backend clab
```

## 9. On the wire

```
make capture DURATION=20
```

While it records, run `uv run abr lab fault H1 --backend clab` in another window. Then open `run/capture.pcapng` as `wireshark/README.md` says, with the filter `abrp.path.domain == "rogue.example"`. The UPDATE has the longer name, and the key ID of its grant is the same as the one of the hop. So rogue has signed the grant itself.

With H3 there are three hops, and they were sent `up`, `down` and `lateral`. A route that went down once may only go further down. That is the leak.
