# Demo

A tour in 10 steps, about 7 minutes. Five companies share a lab, an agent dies, a change comes too late, and then one of the partners turns hostile.

The lab in containers has to run (`make image lab-gen lab-up`, once `make setup tools` is done), and this shortcut saves typing:

```
abr_on() { node=$1; shift; docker exec clab-abr-$node python -P -m abr "$@"; }
```

## 1. Five companies

```
make lab-up
abr_on gw-noc show summary
abr_on gw-noc show routes
```

noc has three neighbors, and there are 6 sessions in the whole lab. Point at `netops.example/change.apply`. The best route goes straight to `east.example` and has preference 200, because east is a lateral peer. The others go over `hub.example`, a provider, with 100.

## 2. A ticket becomes a request

```
docker exec -it clab-abr-noc-ops python -P -m abr noc ticket \
  "Add VLAN 120 to the SR Linux access port facing the new badge reader."
```

Keyword rules read the ticket and pick `netops.example/change.apply.srlinux`. That can change something, so the command asks before it sends anything. Say `y`. Nobody offers exactly this name, so gw-noc takes the route for `change.apply`, and the answer is `done by agent-east`.

With `--brain claude` Claude Haiku picks the name. The runbook says where the key goes.

## 3. The agent of a partner dies

In one window, 20 requests per second for half a minute:

```
abr_on noc-ops noc load netops.example/change.apply --seconds 30
```

In the other one:

```
uv run abr lab fault F1 --backend clab
abr_on gw-noc show routes
```

There is one line for each request, and `by` changes from `agent-east` to `agent-west`. `error` stays `null`, or one request at most has one. The best path is `hub.example west.example` now. Bring agent-east back:

```
uv run abr lab heal --backend clab
```

## 4. The same without routing

```
uv run abr lab scenario B1 B0 --backend clab
```

B1 kills agent-east while gw-noc uses a fixed partner, and every request after that fails. B0 is the same test with routes. Each takes 45 seconds, so start it before you talk about it.

## 5. A change that comes too late

```
uv run abr lab scenario D3-no-limit D3 --backend clab
```

Both cut the link between noc and east for 14 seconds in the middle of changes. TCP goes on trying, so when the link is back, it delivers what the client gave up long ago. Without a limit agent-east applies those changes, and the line says how late. With the limit of 10 seconds gw-east answers `TOO_LATE` instead.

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

## 10. Why I trust the design

```
make tla
```

It checks 8 small models in half a minute. `rogue_origin` is the one to talk about: it checks grants but no hop signatures, like step 7 in mode `origin`, and TLC finds the attack by itself. To see it step by step:

```
cd tla
java -Xmx4g -cp ../vendor/tla2tools.jar tlc2.TLC -config rogue_origin.cfg MC
```

The rogue tells hub that its path is east, rogue. The first domain in it has a real grant, so hub believes the route. That is the reason why every hop is signed.
