"""Every test gets the marker of its folder, so `-m local` selects tests/local and nothing else."""

from pathlib import Path

import pytest

TESTS = Path(__file__).parent


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        item.add_marker(item.path.relative_to(TESTS).parts[0])


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--seeds", default="0:300", help="random histories to run, from:to")


@pytest.fixture
def seeds(request: pytest.FixtureRequest) -> range:
    return range(*map(int, request.config.getoption("--seeds").split(":")))
