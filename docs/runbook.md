# Runbook

How to run the lab, look inside it, break it, and do the usual work on a gateway while requests keep coming.

The commands are for the lab in containers. Every gateway and agent runs as a process inside the container of its node, and the `abr` command is there too. To save typing:

```
abr_on() { node=$1; shift; docker exec clab-abr-$node python -P -m abr "$@"; }
```

The lab without Docker has the same roles as plain processes. Start it with `make local-up` and stop it with `make local-down`. There, `uv run abr show routes --socket run/local/noc/admin.sock` asks gw-noc.

## Start and stop

Once per machine:

```
make setup tools
make image
```

containerlab has to work without sudo, and for that you have to be in the group `clab_admins`.

Then:

```
make lab-up
make lab-down
```

`make lab-up` starts whatever does not run and returns when the lab is healthy, which means that all 6 sessions are established and gw-noc has its 4 routes. You can run it again at any time.

- After a change in `src/`, run `make lab-down lab-up`. The code is mounted into the containers, so it needs no new image.
- After a change of `uv.lock`, run `make image` first.
- After a restart of WSL the containers are still there, but their links are gone. `make lab-up` notices it and deploys them again.
- Grants are valid for 24 hours. When less than an hour is left, `make lab-up` says so. Then run `make lab-down lab-gen lab-up`, which makes all keys, certificates and grants new.

Never restart a container to fix something. It would come back without its links.

## Look

```
uv run abr lab status --backend clab
abr_on gw-noc show summary
abr_on gw-noc show routes
abr_on gw-noc show route netops.example/change.apply
docker exec clab-abr-gw-noc tail /var/log/abr/events.jsonl
```

`status` lists every role, and after that whatever is wrong with sessions and routes. `show summary` has one line per neighbor. `show routes` has all candidates: `*>` is the best one, `*` could be used, and `!` was refused, with the reason behind it. `show route` adds the grant and the result of each check. If a role did not start, its error is in `/var/log/abr/out.log` of its container.

To see it on the wire, read `wireshark/README.md`.

## Send a request

```
abr_on noc-ops noc send netops.example/change.apply "a change" --config /etc/abr/client.yaml
```

The first line of the answer is the context id. Exit code 1 means that the change was not done. Exit code 3 means that nobody can say. Then ask with that id, and do not send the change again before you know:

```
abr_on noc-ops noc ask netops.example/change.apply CONTEXT --config /etc/abr/client.yaml
```

## Send a ticket

`abr noc ticket` takes plain words, picks a capability and sends the ticket there. On the host, with the lab from `make local-up`:

```
uv run abr noc ticket "Is this file hash known bad? 44d88612fea8a8f36de82e1278abb02f" --config run/local/noc/client.yaml
```

It prints the capability and the reason before it sends anything. If the capability can change something, like `host.isolate`, it asks you first. It only picks names from `lab/catalog.yaml` that have a route at this moment. If none of them fits, nothing is sent and the exit code is 1.

With the containers, noc-ops is the computer of the NOC. `-it` lets you answer the question:

```
docker exec -it clab-abr-noc-ops python -P -m abr noc ticket "Add VLAN 120 to the SR Linux access port facing the new badge reader."
```

Keyword rules read the ticket. With `--brain claude` Claude Haiku does, and that needs your own API key. This stores it without leaving it in the history of your shell:

```
(umask 077; mkdir -p .secrets; cat > .secrets/anthropic_api_key)
```

Paste the key, press Enter and then Ctrl-D.

`make brain-eval` gives the 20 test tickets to the keyword rules. `make brain-eval BRAIN=claude` gives them to Claude three times and keeps the answers in `runs/`. The tokens of every call are in `run/usage.jsonl`.

## Break and heal

```
uv run abr lab fault F5 --backend clab
uv run abr lab heal --backend clab
```

| ID | What breaks |
|---|---|
| F1, F2 | agent-east is killed, or frozen |
| F3, F4 | gw-east is killed, or frozen |
| F5, F8 | The link between noc and east is cut, and nobody is told |
| F6 | agent-east is drained and then stopped |
| F7 | agent-hub is killed |
| N1 | 10 ms more in each direction between all domains |
| N2 | Nothing reaches gw-east, but it can still send |
| N3 | noc and east lose 20 percent of all packets |

`heal` undoes all of them, also several at once, and returns when the lab is healthy.

To see what a fault does to requests, run it under load:

```
uv run abr lab scenario F5 --backend clab
make scenarios BACKEND=clab GROUP=faults N=1
```

Each run writes its requests, events and executions into a folder in `runs/`, and prints one line with the result and the limit. All 11 together take about 5 minutes.

## Attack

gw-rogue and gw-hub have the attack tool. It lets them lie to their neighbors, and `heal` ends it:

```
uv run abr lab fault H1 --backend clab
abr_on gw-noc show routes
uv run abr lab heal --backend clab
```

| ID | What happens |
|---|---|
| H1 | gw-rogue offers a more specific name than east, with a grant that it signed itself |
| H1b | The same with a copy of east's grant |
| H2, H2c | gw-rogue invents a path to east |
| H2b | gw-rogue removes the hop of hub from a real path |
| H3, H3b | gw-rogue passes a route of its provider on to its peer |
| H4 | gw-hub tells nobody that agent-west is gone |
| H7 | gw-hub changes the cards of agents |

gw-noc refuses all of them except H4, where the route ends with its lifetime. To see an attack work, switch the checks off first:

```
abr_on gw-noc switch mode=off leak_check=false
```

`abr switch` without a value shows all switches, and `abr reload` sets them back to what the file says. `uv run abr lab status --backend clab` names every gateway whose switches are not normal. The modes are in Section 3.13 of `PROJECT_SPEC.md`.

The same under load, each attack with and without the defense:

```
make scenarios BACKEND=clab GROUP=attacks N=1
```

A gateway outside the lab cannot do any of this. It refuses a file with a `lab` section unless `ABR_LAB=1` is in its environment.

## Compare with no routing

```
uv run abr lab scenario B0 B1 B2 --backend clab
```

agent-east is killed each time, and the requests go on for 45 seconds. B0 is ABRP. In B1 gw-noc always uses east, and in B2 it keeps a list of providers for 30 seconds. For B1 and B2 all sessions are closed and all gateways are switched to a fixed table. Afterwards everything is as it was.

## Write the report

Commit first, because a run with changes that are not in a commit does not count. Then leave the computer alone:

```
make scenarios BACKEND=clab GROUP=faults N=5
make scenarios BACKEND=clab GROUP=attacks N=5
make scenarios BACKEND=clab GROUP=baselines N=5
make report
```

`make report` writes `REPORT.md`, the chart and two parts of the README. If a scenario has fewer than 5 runs with the code of now, it says which one and writes nothing. `uv run abr lab report --check` only compares.

## Build the Internet-Draft

```
make draft
```

This needs `kramdown-rfc`, which is in the package `ruby-kramdown-rfc2629` on Ubuntu 26.04, and writes the text and the HTML into `build/draft/`. The files about all references are in `draft/.refcache/`, so it works without the Internet. After adding a reference, fetch its file once and commit it:

```
cd draft
kramdown-rfc draft-shih-agent-border-routing-00.md > /dev/null
```

`make test` compares the numbers in the draft and in `docs/protocol.md` with the code. If you change a timer, it names the texts that are wrong now.

## Take an agent out of service

Drain it first. The gateway withdraws what the agent offers, and requests that are already on their way are still served.

```
abr_on gw-east drain
abr_on gw-noc show routes
```

When gw-noc shows another best route, give the last requests time to finish. Then stop the agent and do your work. When the agent is back:

```
abr_on gw-east undrain
```

`drain` with the name of a capability takes out only that one.

## Close a session

```
abr_on gw-noc neighbor shut rogue.example
abr_on gw-noc neighbor open rogue.example
```

All routes from that neighbor are gone at once, and it stays that way until you open it again.

A gateway does not write down what you did with `drain`, `shut` and `switch`. After a restart it follows its configuration file again.

## Replace a grant

The owner of the namespace signs a new one, and the gateway of the provider reads it with `abr reload`. In the lab the folder `/etc/abr` of a node is `run/lab/nodes/NODE` on your machine.

```
uv run abr grant issue netops.example/change.apply east.example --max-extra 1 \
  --key run/lab/ns/netops.example.key \
  --out run/lab/nodes/gw-east/grants/netops.example_change.apply.grant
abr_on gw-east reload
```

## Replace the key of a domain

A domain signs its routes with its key, and every other domain has the public half in `domains.yaml`. There can be two keys for each domain, so nobody has to change at the same moment. These are the steps for east.example.

1. Make the new key.

   ```
   uv run abr key new run/lab/nodes/gw-east/new.key
   ```

2. Add the public key that it printed to the entry of east.example in the `domains.yaml` of every gateway. Then tell all of them:

   ```
   for gw in noc east west hub rogue; do abr_on gw-$gw reload; done
   ```

3. Set `domain_key: /etc/abr/new.key` in `run/lab/nodes/gw-east/gateway.yaml` and run `abr_on gw-east reload`. From now on gw-east signs with the new key. If `abr_on gw-noc show routes` has a `!` and `unknown_key` for a route of east.example, that gateway does not know the new key yet.

4. Wait 60 seconds, the lifetime of a route. Then remove the old key from every `domains.yaml` and reload all gateways again.

Requests go on all the time. If the old key was stolen, do step 4 at once, because the thief can sign until the last domain has removed it.

In the lab, `make lab-down lab-gen lab-up` brings back the usual state. Do that before you use the lab without Docker again, which still has the old key in its configuration.

`abr reload` changes everything or nothing. If a file is wrong, the gateway goes on with what it had and the command says why.

A TLS certificate is only read at the start. Replace the files and restart the gateway. Its neighbors use other routes meanwhile.
