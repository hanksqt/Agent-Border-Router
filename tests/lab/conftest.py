"""The lab in containers. There is only one on a machine, so the tests use the one that runs."""

import subprocess

import pytest

from abr import LabNotReady
from abr.lab import gen
from abr.lab.clab import ClabBackend


@pytest.fixture(scope="session")
def lab():
    lab = ClabBackend(gen.FILE, gen.RUN)
    if len(lab.look()) != 12:
        raise LabNotReady("the lab is not up, run make lab-up")
    yield lab
    lab.up()  # whatever a test broke


@pytest.fixture
def healthy(lab):
    lab.up()
    return lab


@pytest.fixture(scope="session")
def inside():
    """Runs a command in the container of a node: exit code and output."""

    def run(node, *argv):
        command = ["docker", "exec", f"clab-abr-{node}", *argv]
        done = subprocess.run(command, capture_output=True, text=True, timeout=30)
        return done.returncode, done.stdout + done.stderr

    return run
