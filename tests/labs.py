"""The whole lab for one test file, on addresses that nobody else on this machine uses."""

import contextlib
import socket

import yaml

from abr.lab import gen
from abr.lab.backend import LocalBackend


@contextlib.contextmanager
def own_lab(folder):
    """The five domains of lab/lab.yaml, not started yet."""
    with _five_numbers() as first:
        tree = yaml.safe_load(gen.FILE.read_text())
        for number, domain in enumerate(tree["domains"].values(), first):
            domain["loopback"] = number
        tree["dns"]["loopback"] = f"127.{first}.0.22"
        file = folder / "lab.yaml"
        file.write_text(yaml.safe_dump(tree, sort_keys=False))
        backend = LocalBackend(file, folder / "run")
        try:
            yield backend
        finally:
            backend.down()
        for log in backend.run.glob("local/*/*.log"):
            assert "Traceback" not in log.read_text(), f"{log}:\n{log.read_text()[-2000:]}"


@contextlib.contextmanager
def _five_numbers():
    """The first of five second octets. An open socket keeps them, also from other test runs."""
    for first in range(100, 250, 5):
        with socket.socket() as mine:
            try:
                mine.bind((f"127.{first}.0.1", 61179))  # no role uses this address
            except OSError:
                continue
            yield first
            return
    raise OSError("30 other labs are running")
