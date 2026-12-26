"""Every test gets the marker of its folder, so `-m local` selects tests/local and nothing else."""

import logging
import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from sessions import make_certificates

TESTS = Path(__file__).parent
os.environ["OTEL_INSTRUMENTATION_A2A_SDK_ENABLED"] = "false"  # the SDK warns about it otherwise


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        item.add_marker(item.path.relative_to(TESTS).parts[0])


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--seeds", default="0:300", help="random histories to run, from:to")


@pytest.fixture
def seeds(request: pytest.FixtureRequest) -> range:
    return range(*map(int, request.config.getoption("--seeds").split(":")))


@pytest.fixture(autouse=True)
def nothing_fails_unseen() -> Iterator[None]:
    """asyncio only logs an error in a callback or in a task that nobody waits for.

    Such a task is noticed when it is thrown away, so this can also be a test after the guilty one.
    """
    seen: list[str] = []

    class Watch(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            text = self.format(record)
            if "coro=<ActiveTask." not in text:  # the SDK logs the errors of its own tasks itself
                seen.append(text)

    watch, logger = Watch(logging.ERROR), logging.getLogger("asyncio")
    logger.addHandler(watch)
    yield
    logger.removeHandler(watch)
    assert not seen, "\n".join(seen)


@pytest.fixture(scope="session")
def certificates(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return make_certificates(tmp_path_factory.mktemp("tls"))
