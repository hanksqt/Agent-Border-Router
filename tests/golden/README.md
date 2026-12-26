# Golden files

| File | Content |
|---|---|
| `vectors.json` | The test vectors of [the protocol, Section 27](../../docs/protocol.md#27-test-vectors): keys, 7 messages, and the hashes and signatures behind them |
| `abrp-clear.pcap` | The same 7 messages, one per TCP segment, without TLS |
| `abrp-tls.pcapng` | A real session between east and hub, inside TLS. The TLS keys are in the file, so Wireshark can decrypt it |

The private keys in `vectors.json` are seeds like 32 times `01`. Anybody can guess them, so use them for tests only.

That section prints the UPDATE with two hops only as a SHA-256. I put its octets together from the first UPDATE and signature 2, and they give that hash.

To make `abrp-clear.pcap` again, run this in the root of the repo:

```
python3 - <<'E' | text2pcap -q -F pcap -T 50000,61179 - tests/golden/abrp-clear.pcap
import json
messages = json.load(open("tests/golden/vectors.json"))["messages"]
for name in ("open", "keepalive", "update_hop_1", "update_hops_1_2", "end_of_rib", "withdraw", "notification"):
    print("0000", bytes.fromhex(messages[name]["hex"]).hex(" "))
E
```

In `abrp-tls.pcapng` east announces one route, takes it back and then says nothing more. Hub waits 3 seconds, sends NOTIFICATION 4/0 and resets the connection. The certificates and TLS keys were made for this one capture and protect nothing.

To make it again, run this in the root of the repo. It needs `tcpdump` and `editcap`, but no root, because `unshare` gives it a private network to capture in:

```
export ABR_LAB=1 ABR_TEST_HOST=0.2 PYTHONPATH=tests
unshare -rn uv run python tests/golden/capture_tls.py
```
