"""Every test gets the marker of its folder, so `-m local` selects tests/local and nothing else."""

import os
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


@pytest.fixture(scope="session")
def certificates(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return make_certificates(tmp_path_factory.mktemp("tls"))
