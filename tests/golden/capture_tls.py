"""Makes abrp-tls.pcapng: one session inside TLS that ends with an expired hold timer.

Run it from the root of the repo. The new network it gets from unshare is empty, so capturing in
there needs no rights on the machine:

    export ABR_LAB=1 ABR_TEST_HOST=0.2 PYTHONPATH=tests
    unshare -rn uv run python tests/golden/capture_tls.py
"""

import asyncio
import shutil
import signal
import subprocess
import tempfile
import time
from pathlib import Path

from sessions import (
    CUSTOMER,
    EAST,
    HUB,
    PORT,
    PROVIDER,
    Gateway,
    Neighbor,
    address,
    client_context,
    context,
    make_certificates,
)
from vectors import AT_HUB

from abr.pki import log_keys
from abr.wire.messages import Update

TARGET = Path(__file__).with_name("abrp-tls.pcapng")


async def session(certificates, keys):
    """East announces one route, asks for it back and then falls silent."""
    async with Gateway(certificates, HUB, {EAST: PROVIDER}):
        tls = context(client_context, certificates, EAST)
        log_keys(tls, keys)
        streams = await asyncio.open_connection(
            address(HUB), PORT, local_addr=(address(EAST), 0), ssl=tls, server_hostname=f"gw.{HUB}"
        )
        east = await Neighbor(EAST, *streams).establish(CUSTOMER)
        east.send(Update(route=AT_HUB), Update(), Update(withdrawn=(AT_HUB.capability,)))
        while await east.read():
            pass


def main():
    subprocess.run(["ip", "link", "set", "lo", "up"], check=True)
    with tempfile.TemporaryDirectory() as name:
        folder = Path(name)
        capture = subprocess.Popen(
            ["tcpdump", "-Z", "root", "-i", "lo", "--immediate-mode", "-w", folder / "in.pcap"],
            stderr=subprocess.PIPE,
            text=True,
        )
        while "listening on" not in capture.stderr.readline():
            pass
        asyncio.run(session(make_certificates(folder), folder / "keys.log"))
        time.sleep(0.5)
        capture.send_signal(signal.SIGINT)
        capture.communicate()
        secrets = f"tls,{folder / 'keys.log'}"
        subprocess.run(
            ["editcap", "--inject-secrets", secrets, folder / "in.pcap", folder / "out.pcapng"],
            check=True,
        )
        shutil.copy(folder / "out.pcapng", TARGET)


main()
