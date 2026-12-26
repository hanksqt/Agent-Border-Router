import pytest
from sessions import Neighbor, make_certificates


@pytest.fixture(scope="session")
def certificates(tmp_path_factory):
    return make_certificates(tmp_path_factory.mktemp("tls"))


@pytest.fixture(autouse=True)
async def neighbors_hang_up():
    yield
    while Neighbor.opened:
        writer = Neighbor.opened.pop()  # by name, or it is gone before abort() is called
        writer.transport.abort()
