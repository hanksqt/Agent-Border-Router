"""The lab in 12 containers (Sections 4.3 to 4.6 and 4.15)."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager, suppress
from functools import partial
from pathlib import Path
from signal import Signals
from tempfile import TemporaryDirectory
from typing import Any

import yaml

from abr import ROOT, LabNotReady, jsonl
from abr.lab import gen
from abr.lab.backend import EAST, NOC, STOP, Backend, LocalBackend, processes

TOPOLOGY = ROOT / "lab/abr.clab.yml"
NAME = "abr"  # of the lab, as in the topology file
IMAGE = "abr-node:0.1"
ABR = ["python", "-P", "-m", "abr"]
OUTPUT = "/var/log/abr/out.log"
KEYS = "/var/log/abr/keys.log"
# On inet, eth1 leads to gw-noc. It ends when nobody holds its input open any more
RECORD = "tcpdump --immediate-mode -i eth1 -w - & read _; kill $!; wait $!"
# Undoes all that _cut and _spoil can do. Most of it is not there, so errors mean nothing
HEAL = """
ip rule del prio 100; ip rule del prio 101
for port in 1 2 3 4 5; do tc qdisc del dev eth$port root; done
true
"""


class ClabBackend(Backend):
    """Every role is a process in the container of its node.

    The containers only sleep. They are never stopped to break something, because a container that
    was started again has lost its links.
    """

    name = "clab"

    def __init__(self, file: Path, run: Path) -> None:
        super().__init__(file, run)
        agent, gateway = (
            " ".join([*ABR, kind, "--config", f"/etc/abr/{kind}.yaml"])
            for kind in ("agent", "gateway")
        )
        self.commands = {"dns": "coredns -conf /etc/abr/Corefile"}
        self.commands |= dict.fromkeys(self.agents, agent)
        self.commands |= dict.fromkeys(self.gateways.values(), gateway)
        self.containers: dict[str, str] = {}  # once somebody has looked

    def missing(self) -> list[str]:
        """Also what a fault has left on inet. Nobody else would notice a delay."""
        found = super().missing()
        if "inet" in self.containers.values():
            for line in self._exec("inet", "sh", "-c", "ip rule; tc qdisc").splitlines():
                if "blackhole" in line or "netem" in line:
                    found.append(f"inet still has a fault: {' '.join(line.split())}")
        return found

    def heal(self) -> float:
        self._exec("inet", "sh", "-c", HEAL)
        return super().heal()

    def faults(self) -> dict[str, Callable[[], object]]:
        return super().faults() | {
            "F5": self._cut,
            "F8": self._cut,
            "N1": lambda: self._spoil("delay 10ms", 1, 2, 3, 4, 5),
            "N2": lambda: self._spoil("loss 100%", 2),
            "N3": lambda: self._spoil("loss 20%", 1, 2),
        }

    def _cut(self) -> None:
        """Nothing gets from gw-noc to gw-east any more or back, and nobody hears about it."""
        noc, east = (self.lab.domains[domain].wan for domain in (NOC, EAST))
        there = f"ip rule add from {noc} to {east} blackhole prio 100"
        self._exec(
            "inet", "sh", "-c", f"{there} && ip rule add from {east} to {noc} blackhole prio 101"
        )

    def _spoil(self, how: str, *ports: int) -> None:
        """For everything that leaves inet through these ports."""
        each = [f"tc qdisc add dev eth{port} root netem {how}" for port in ports]
        self._exec("inet", "sh", "-c", " && ".join(each))

    @contextmanager
    def capture(self, file: Path) -> Iterator[None]:
        """Records what gw-noc exchanges with other domains. The TLS keys are in the file, too.

        Its sessions begin anew, because nobody can decrypt one without its first packets.
        """
        _run("editcap", "--version")  # it comes last, and then the recording would be lost
        command = ["docker", "exec", "--interactive", _container("inet"), "sh", "-c", RECORD]
        pipe = subprocess.PIPE
        with TemporaryDirectory() as folder:
            packets, keys, both = (Path(folder, name) for name in ("pcap", "keys", "pcapng"))
            with (
                packets.open("wb") as output,
                subprocess.Popen(
                    command, stdin=pipe, stdout=output, stderr=pipe, text=True
                ) as recorder,
            ):
                said = ""
                for said in recorder.stderr or ():
                    if "listening on" in said:
                        break
                else:
                    raise LabNotReady(f"docker exec: {said.strip()}")
                self._begin_anew()
                yield
                recorder.communicate()  # closes its input
            keys.write_text("".join(self._exec(one, "cat", KEYS) for one in self.gateways.values()))
            _run("editcap", "--inject-secrets", f"tls,{keys}", str(packets), str(both))
            shutil.copyfile(both, file)

    def _begin_anew(self) -> None:
        """All sessions of gw-noc that there are, one at a time, so that it keeps the others."""
        for one in self.admin(NOC, "GET", "/summary")["neighbors"]:
            if one["state"] == "established":
                for action in ("shut", "open"):
                    self.admin(NOC, "POST", "/neighbor", domain=one["domain"], action=action)
                self.wait([self.gateways[NOC]], partial(self._no_session, one["domain"]))

    def _no_session(self, neighbor: str) -> list[str]:
        return [
            f"the session with {neighbor} is {one['state']}"
            for one in self.admin(NOC, "GET", "/summary")["neighbors"]
            if one["domain"] == neighbor and one["state"] != "established"
        ]

    def look(self) -> dict[str, str]:
        """The nodes whose containers run, by the ID of the container."""
        form = '{{.ID}} {{.Label "clab-node-name"}} {{.State}} {{.Label "clab-topo-file"}}'
        ours = ["--filter", f"label=containerlab={NAME}"]
        found = {}
        for line in _run("docker", "ps", "--all", "--no-trunc", *ours, "--format", form).split(
            "\n"
        ):
            if line:
                container, node, state, topology = line.split(" ", 3)
                if Path(topology).resolve() != TOPOLOGY:
                    raise LabNotReady(f"{topology} has a lab with this name, stop that one first")
                if state == "running":
                    found[container] = node
        return found

    def deploy(self) -> None:
        self.containers = self.look()
        nodes = yaml.safe_load(TOPOLOGY.read_text())["topology"]["nodes"]
        if set(self.containers.values()) == set(nodes):
            return
        try:
            _run("docker", "image", "inspect", IMAGE)
        except LabNotReady:
            raise LabNotReady(f"there is no image {IMAGE}, run make image") from None
        # This also removes what is left of an older one
        _run("containerlab", "deploy", "--topo", str(TOPOLOGY), "--reconfigure")
        self.containers = {}

    def processes(self) -> dict[int, tuple[str, str]]:
        """As this machine sees them. The control group names the container of each."""
        self.containers = self.containers or self.look()

        def role(process: Path, line: str) -> str | None:
            if line in self.commands.values():
                group = (process / "cgroup").read_text()
                container = re.search(r"docker[-/]([0-9a-f]{64})", group)
                return self.containers.get(container[1]) if container else None
            return None

        return processes(role)

    def start(self, role: str) -> None:
        # docker exec -d throws the output away, and says nothing about what happens later
        self._exec(role, "sh", "-c", f"exec {self.commands[role]} >> {OUTPUT} 2>&1", detach=True)
        self.until(role, "running", f"{role} does not start")

    def kill(self, role: str, number: Signals) -> None:
        self._exec(role, "pkill", "--signal", str(number.value), "--full", self.commands[role])

    def admin(self, domain: str, method: str, path: str, /, **body: object) -> dict[str, Any]:
        question = ["/run/abr/admin.sock", method, path, json.dumps(body)]
        inside = ["python", "-P", "-m", "abr.ask", *question]
        said = json.loads(self._exec(self.gateways[domain], *inside))
        if why := said.get("failed"):
            raise OSError(why)
        if why := said.get("refused"):
            raise ValueError(why)
        answer: dict[str, Any] = said["answer"]
        return answer

    def client(self, domain: str, node: str, file: str, *argv: str) -> list[str]:
        command = [*ABR, "noc", *argv, "--config", f"/etc/abr/{file}"]
        return ["docker", "exec", _container(node), *command]

    def versions(self) -> dict[str, str]:
        return {
            "docker": _run("docker", "version", "--format", "{{.Server.Version}}").strip(),
            "containerlab": _run("containerlab", "version", "--short").strip(),
        }

    def read(self, role: str, name: str) -> Iterable[dict[str, Any]]:
        with TemporaryDirectory() as folder:
            copy = Path(folder, name)
            _run("docker", "cp", f"{_container(role)}:/var/log/abr/{name}.jsonl", str(copy))
            return list(jsonl.read(copy))

    def last_words(self, role: str) -> str:
        return self._exec(role, "tail", "--lines=1", OUTPUT).strip() or "it said nothing"

    def stop(self) -> None:
        """Also a load that goes on because somebody has only interrupted its docker exec."""
        with suppress(LabNotReady):  # there is none
            self._exec(self.lab.domains[NOC].host, "pkill", "--full", "abr noc load")
        for role, _ in self.processes().values():
            with suppress(LabNotReady):  # it has just ended by itself
                self.kill(role, Signals.SIGKILL)
        end = time.monotonic() + STOP
        while left := self.processes():
            if time.monotonic() > end:
                raise LabNotReady(f"{', '.join(role for role, _ in left.values())} did not stop")
            time.sleep(0.02)

    def down(self) -> None:
        self.look()
        _run("containerlab", "destroy", "--topo", str(TOPOLOGY), "--cleanup")
        self.containers = {}

    def _exec(self, node: str, *argv: str, detach: bool = False) -> str:
        return _run("docker", "exec", *["--detach"][: int(detach)], _container(node), *argv)


def renew(file: Path, run: Path) -> gen.LabData:
    """Makes everything in `run` new. Raises ValueError while one of the two labs uses it."""
    if set(LocalBackend(file, run).states().values()) != {"stopped"}:
        raise ValueError("the lab is running, stop it first: abr lab down")
    with suppress(LabNotReady):  # there is no Docker, or the containers belong to another copy
        if run.resolve() == TOPOLOGY.parents[1] / "run" and ClabBackend(file, run).look():
            raise ValueError("the lab is running, stop it first: abr lab down --backend clab")
    return gen.generate(file, run)


def _container(node: str) -> str:
    return f"clab-{NAME}-{node}"


def _run(*command: str) -> str:
    """What it printed. Raises LabNotReady if it failed or is not here."""
    try:
        done = subprocess.run(command, capture_output=True, text=True)
    except FileNotFoundError:
        raise LabNotReady(f"{command[0]} is not installed") from None
    if done.returncode:
        said = done.stderr.strip().splitlines() or [f"exit code {done.returncode}"]
        raise LabNotReady(f"{' '.join(command[:2])}: {said[-1]}")
    return done.stdout
