"""East as a process of its own, so that a test can freeze it: frozen.py <folder of certificates>"""

import asyncio
import sys
from pathlib import Path

from sessions import CUSTOMER, EAST, HUB, Gateway


async def main():
    async with Gateway(Path(sys.argv[1]), EAST, {HUB: CUSTOMER}) as east:
        await east.task


asyncio.run(main())
