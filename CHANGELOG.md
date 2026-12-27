# Changelog

## 1.0.0

The first release, December 2026.

- ABRP version 1, in [docs/protocol.md](docs/protocol.md) and as an Internet-Draft in [draft/](draft/draft-shih-agent-border-routing-00.md)
- The gateway `abr`: sessions over TLS 1.3, signed grants and paths, a leak check, A2A 1.0 forwarding with retries that never run a change twice, health checks, discovery through DNS, and commands to look inside and to change things while it runs
- A lab with five companies, as processes on one machine or as 12 containers, with faults, attacks and scenarios that write their results into [REPORT.md](REPORT.md)
- Two TLA+ models, test vectors, and a Wireshark dissector
- Tests with the A2A conformance kit and the DNS-AID library
- `abr noc ticket`, which picks a capability for a ticket, with keyword rules or with Claude
