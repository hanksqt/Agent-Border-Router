import pytest
from sessions import Neighbor


@pytest.fixture(autouse=True)
async def neighbors_hang_up():
    yield
    while Neighbor.opened:
        writer = Neighbor.opened.pop()  # by name, or it is gone before abort() is called
        writer.transport.abort()
