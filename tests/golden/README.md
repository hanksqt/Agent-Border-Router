# Golden files

| File | Content |
|---|---|
| `vectors.json` | The test vectors of `PROJECT_SPEC.md`, Section 3.27: keys, 7 messages, and the hashes and signatures behind them |
| `abrp-clear.pcap` | The same 7 messages, one per TCP segment, without TLS |

The private keys in `vectors.json` are seeds like 32 times `01`. Anybody can guess them, so use them for tests only.

The spec prints the UPDATE with two hops only as a SHA-256. I put its octets together from the first UPDATE and signature 2, and they give that hash.

To make `abrp-clear.pcap` again, run this in the root of the repo:

```
python3 - <<'E' | text2pcap -q -F pcap -T 50000,61179 - tests/golden/abrp-clear.pcap
import json
messages = json.load(open("tests/golden/vectors.json"))["messages"]
for name in ("open", "keepalive", "update_hop_1", "update_hops_1_2", "end_of_rib", "withdraw", "notification"):
    print("0000", bytes.fromhex(messages[name]["hex"]).hex(" "))
E
```
