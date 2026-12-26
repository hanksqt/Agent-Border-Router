# /// script
# requires-python = ">=3.14"
# dependencies = [
#   "dns-aid @ git+https://github.com/dns-aid/dns-aid-core@a4e60639984e6aa93a63aaebfc7bf1a3f4b88e09",
#   "structlog",
# ]
#
# [tool.uv]
# exclude-newer = "2026-12-26T00:00:00Z"
# ///
"""Looks for the gateway of a domain with the DNS-AID library: run-dns-aid.py DOMAIN IP#PORT.

`uv run` reads the lines above and gives this script an environment of its own.
"""

import asyncio
import sys

import structlog
from dns_aid import discover

# Its log would go to stdout, between the lines that we print
structlog.configure(logger_factory=structlog.PrintLoggerFactory(sys.stderr))


async def main(domain: str, server: str) -> None:
    found = await discover(
        domain, protocol="a2a", name="gw", enrich_endpoints=False, nameservers=server
    )
    for agent in found.agents:
        print(agent.name, agent.protocol.value, agent.target_host, agent.port)


asyncio.run(main(*sys.argv[1:]))
