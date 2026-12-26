"""The lab while it runs: start it, break it, heal it, stop it (Sections 4.5, 4.10 and 4.15)."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from abc import ABC, abstractmethod
from collections.abc import Callable, Collection, Iterable
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from functools import partial
from pathlib import Path
from signal import Signals
from typing import Any, Literal

from abr import ROOT, LabNotReady, jsonl
from abr.ask import ask
from abr.config import load
from abr.lab import gen

type State = Literal["running", "frozen", "stopped"]

COREDNS = ROOT / "vendor/coredns"
ABR = [sys.executable, "-P", "-m", "abr"]  # -P: import nothing from the current folder
READY = 15.0  # seconds
STOP = 5.0

NOC, EAST, WEST, HUB = "noc.example", "east.example", "west.example", "hub.example"
ROGUE = "rogue.example"
LIES = ("H1", "H1b", "H2", "H2b", "H2c", "H3", "H3b")  # what gw-rogue can tell gw-noc
MANY = 1000  # names that east and west announce in C1, each of them all
CORRECTED = 1.0  # seconds until the directory of B2 no longer names a dead provider
# Section 4.5: the best routes of gw-noc in a healthy lab, with their paths, nearest domain first
ROUTES = {
    "netops.example/change.apply": [EAST],
    "netops.example/diag.path": [HUB],
    "secops.example/ioc.lookup": [HUB],
    "secops.example/host.isolate": [HUB, WEST],
}


def processes(role: Callable[[Path, str], str | None]) -> dict[int, tuple[str, str]]:
    """The role and the state (the letter that ps shows) of every process that has a role.

    `role` gets the folder of a process in /proc and its command line.
    """
    found = {}
    for process in Path("/proc").glob("[0-9]*"):
        with suppress(OSError):  # it has just ended
            line = os.fsdecode((process / "cmdline").read_bytes()).replace("\0", " ").rstrip()
            if name := role(process, line):
                state = (process / "stat").read_text().rpartition(") ")[2][0]
                found[int(process.name)] = name, state
    return found


class Backend(ABC):
    """What both labs can do. A subclass knows how to reach a role, and the rest is the same.

    A role is a process with the name of its node: dns, agent-east, gw-east and so on.
    """

    name: str

    def __init__(self, file: Path, run: Path) -> None:
        self.file, self.run = file, run.resolve()
        try:  # what runs now was made from this copy, and the file may have changed since
            self.lab = load(self.run / "lab/lab.yaml", gen.LabData)
        except OSError, ValueError:
            self.lab = load(file, gen.LabData)
        domains = self.lab.domains.items()
        self.agents = [data.host for domain, data in domains if self.lab.offers(domain)]
        self.gateways = {domain: f"gw-{data.short}" for domain, data in domains}
        self.roles = ["dns", *self.agents, *self.gateways.values()]

    @abstractmethod
    def processes(self) -> dict[int, tuple[str, str]]:
        """The role and the state (the letter that ps shows) of every process of this lab."""

    @abstractmethod
    def start(self, role: str) -> None: ...

    @abstractmethod
    def kill(self, role: str, number: Signals) -> None:
        """Sends a signal to a role that runs."""

    @abstractmethod
    def admin(self, domain: str, method: str, path: str, /, **body: object) -> dict[str, Any]:
        """Asks the gateway of a domain, as the abr command does."""

    @abstractmethod
    def client(self, domain: str, node: str, file: str, *argv: str) -> list[str]:
        """The command line of `abr noc ...` on this node, with one of its files."""

    def noc(self, *argv: str) -> list[str]:
        """Where the network operator types it."""
        return self.client(NOC, self.lab.domains[NOC].host, "client.yaml", *argv)

    def straight(self, *argv: str) -> list[str]:
        """From gw-east to its own agent. Nobody else can reach that one directly (C2)."""
        return self.client(EAST, self.gateways[EAST], "straight.yaml", *argv, "--straight")

    @abstractmethod
    def read(self, role: str, name: str) -> Iterable[dict[str, Any]]:
        """The events of a gateway or the executions of an agent."""

    @abstractmethod
    def last_words(self, role: str) -> str: ...

    @abstractmethod
    def stop(self) -> None:
        """No role runs afterwards."""

    def down(self) -> None:
        """Nothing of this lab is left afterwards, except for its files in `run`."""
        self.stop()

    @abstractmethod
    def deploy(self) -> None:
        """Whatever has to be there before the first role can start. Raises LabNotReady."""

    def up(self) -> float:
        """Starts whatever does not run. Returns the seconds until the lab was healthy."""
        if not (self.run / "lab/lab.yaml").exists():
            gen.generate(self.file, self.run)
        gen.check(self.file, self.run)
        self.deploy()
        return self.heal()

    def states(self) -> dict[str, State]:
        """What every role does now."""
        found: dict[str, State] = dict.fromkeys(self.roles, "stopped")
        for role, state in self.processes().values():
            found[role] = "frozen" if state == "T" else "running"
        return found

    def heal(self) -> float:
        """Undoes every fault, also several at once. Returns the seconds until all was healthy."""
        began = time.monotonic()
        for role, state in self.states().items():
            if state == "frozen":
                self.signal(role, Signals.SIGCONT)
            if state == "stopped":
                self.start(role)
        with ThreadPoolExecutor() as pool:
            list(pool.map(self._open, self.gateways))
        self.wait(self.roles, self.missing)
        return time.monotonic() - began

    def _open(self, domain: str) -> None:
        """Undoes what an operator has closed, and all switches for experiments."""
        self.wait([self.gateways[domain]], partial(self._silent, domain))
        self.admin(domain, "POST", "/reload")
        self.admin(domain, "POST", "/undrain")
        for neighbor in self.lab.roles(domain):
            self.admin(domain, "POST", "/neighbor", domain=neighbor, action="open")

    def signal(self, role: str, number: Signals) -> None:
        """Returns when the role has obeyed. Raises LabNotReady if it does not, or does not run."""
        if self.states()[role] == "stopped":
            raise LabNotReady(f"{role} is stopped")
        self.kill(role, number)
        wanted: dict[Signals, State] = {Signals.SIGSTOP: "frozen", Signals.SIGCONT: "running"}
        self.until(role, wanted.get(number, "stopped"), f"{role} does not obey {number.name}")

    def until(self, role: str, wanted: State, otherwise: str) -> None:
        """Raises LabNotReady, and says why, if the role does not get there."""
        end = time.monotonic() + STOP
        while self.states()[role] != wanted:
            if time.monotonic() > end:
                raise LabNotReady(otherwise)
            time.sleep(0.005)

    def wait(self, roles: Collection[str], problems: Callable[[], list[str]]) -> None:
        """Until there are no problems. Raises LabNotReady if one of these roles stops."""
        end = time.monotonic() + READY
        while found := problems():
            for role, state in self.states().items():
                if role in roles and state == "stopped":
                    raise LabNotReady(f"{role} is stopped: {self.last_words(role)}")
            if time.monotonic() > end:
                raise LabNotReady(f"after {READY:.0f} s: {', '.join(found)}")
            time.sleep(0.05)

    def usage(self, role: str) -> tuple[float, int]:
        """The CPU seconds of a role since its start, and the octets of memory it has now."""
        [pid] = [pid for pid, (name, _) in self.processes().items() if name == role]
        # proc(5): state is field 3, utime and stime are 14 and 15, rss is 24
        fields = Path(f"/proc/{pid}/stat").read_text().rpartition(") ")[2].split()
        ticks, pages = int(fields[11]) + int(fields[12]), int(fields[21])
        return ticks / os.sysconf("SC_CLK_TCK"), pages * os.sysconf("SC_PAGE_SIZE")

    def versions(self) -> dict[str, str]:
        """What this lab needs beyond Python, for the record of a run."""
        return {}

    def stopped(self) -> list[str]:
        """Every role that does not run."""
        return [f"{role} is {state}" for role, state in self.states().items() if state != "running"]

    def missing(self) -> list[str]:
        """What is not as in Section 4.5. Nothing means healthy."""
        if found := self.stopped():
            return found
        questions = [(domain, "/summary") for domain in self.gateways] + [(NOC, "/routes")]
        try:
            with ThreadPoolExecutor() as pool:
                *summaries, answer = pool.map(
                    lambda one: self.admin(one[0], "GET", one[1]), questions
                )
        except OSError as error:  # it has only just been started
            return [str(error)]
        for summary in summaries:
            for one in summary["neighbors"]:
                if one["state"] != "established":
                    ends = f"the session of {summary['domain']} with {one['domain']}"
                    found.append(f"{ends} is {one['state']}")
            if switches := ", ".join(summary["lab"]):
                role = self.gateways[summary["domain"]]
                found.append(f"{role} has other switches than normal: {switches}")
        routes = answer["routes"]
        best = {one["capability"]: one["path"][::-1] for one in routes if one["best"]}
        for name in sorted(ROUTES.keys() | best.keys()):
            if name not in best:
                found.append(f"gw-noc has no route for {name}")
            elif best[name] != ROUTES.get(name):
                found.append(f"gw-noc reaches {name} over {' '.join(best[name])}")
        for one in routes:
            if one["reason"]:
                what = f"{one['capability']} from {one['via']}"
                found.append(f"gw-noc refuses {what}: {one['reason']}")
        return found

    def _silent(self, domain: str) -> list[str]:
        try:
            self.admin(domain, "GET", "/summary")
        except OSError as error:
            return [str(error)]
        return []

    # Sections 4.15 and 4.16

    def faults(self) -> dict[str, Callable[[], object]]:
        return {
            "F1": lambda: self.signal("agent-east", Signals.SIGKILL),
            "F2": lambda: self.signal("agent-east", Signals.SIGSTOP),
            "F3": lambda: self.signal("gw-east", Signals.SIGKILL),
            "F4": lambda: self.signal("gw-east", Signals.SIGSTOP),
            "F6": self._drain_and_stop,
            "F7": lambda: self.signal("agent-hub", Signals.SIGKILL),
            "F8": lambda: self.admin(NOC, "POST", "/neighbor", domain=EAST, action="shut"),
            "H0": partial(self._attack, ROGUE, "H0"),
            **{kind: partial(self._lie, kind) for kind in LIES},
            "H4": self._hide_a_withdrawal,
            "H7": partial(self._attack, HUB, "H7"),
            "B2": self._correct_the_directory,
            "C1": self._announce_more,
            "none": lambda: None,
        }

    def fault(self, name: str) -> float:
        """Breaks something. Returns the time right before."""
        faults = self.faults()
        if name not in faults:
            raise ValueError(f"{name} is not possible in this lab, only {', '.join(faults)}")
        t0 = time.time()
        faults[name]()
        return t0

    def _drain_and_stop(self) -> None:
        self.admin(EAST, "POST", "/drain")
        time.sleep(2)
        self.signal("agent-east", Signals.SIGTERM)

    def _attack(self, domain: str, kind: str) -> None:
        self.admin(domain, "POST", "/lab", attack=kind)

    def _lie(self, kind: str) -> None:
        """Returns when gw-noc has heard it. A run without the lie would look like a defense."""
        self._attack(ROGUE, kind)
        self.wait([self.gateways[NOC], self.gateways[ROGUE], "agent-rogue"], self._no_lie)

    def _no_lie(self) -> list[str]:
        routes = self.admin(NOC, "GET", "/routes")["routes"]
        heard = any(ROGUE in one["path"] for one in routes)
        return [] if heard else [f"gw-noc has heard nothing from {ROGUE}"]

    def _hide_a_withdrawal(self) -> None:
        self._attack(HUB, "H4")
        self.signal("agent-west", Signals.SIGKILL)

    def _correct_the_directory(self) -> None:
        """Its operator notices it soon, and that is generous."""
        self.signal("agent-east", Signals.SIGKILL)
        time.sleep(CORRECTED)
        self.admin(NOC, "POST", "/lab", providers=[WEST])

    def _announce_more(self) -> None:
        with ThreadPoolExecutor() as pool:  # both at the same moment
            list(pool.map(lambda one: self.admin(one, "POST", "/lab", extra=MANY), (EAST, WEST)))

    def collect(self, folder: Path, start: float) -> None:
        """All events and all executions since then, each in one file and in their order."""
        for name, roles in ("events", self.gateways.values()), ("executions", self.agents):
            lines = [line for role in roles for line in self.read(role, name) if line["t"] >= start]
            lines.sort(key=lambda line: line["t"])
            text = "".join(json.dumps(line) + "\n" for line in lines)
            (folder / f"{name}.jsonl").write_text(text)


# What this very process has started, for any lab, and the command lines
_children: dict[subprocess.Popen[bytes], str] = {}


class LocalBackend(Backend):
    """Every role is a process on loopback addresses (Section 4.10)."""

    name = "local"

    def __init__(self, file: Path, run: Path) -> None:
        super().__init__(file, run)
        # Every command ends with a file in the folder where this role keeps all others
        local = self.run / "local"
        self.commands = {"dns": [str(COREDNS), "-conf", str(local / "dns/Corefile")]}
        for domain, data in self.lab.domains.items():
            for role, kind in (data.host, "agent"), (self.gateways[domain], "gateway"):
                file = local / data.short / f"{kind}.yaml"
                self.commands[role] = [*ABR, kind, "--config", str(file)]

    def _file(self, role: str, name: str) -> Path:
        return Path(self.commands[role][-1]).with_name(name)

    def _log(self, role: str) -> Path:
        return Path(self.commands[role][-1]).with_suffix(".log")

    def processes(self) -> dict[int, tuple[str, str]]:
        """If another command has started a role, its whole command line tells what it is.

        A file with IDs would be out of date after a crash, and by then an ID can belong to
        somebody else.
        """
        mine = {child.pid: line for child, line in _children.items() if child.poll() is None}
        roles = {" ".join(self.commands[role]): role for role in self.roles}
        # The command line of a child is still empty in its first moment
        return processes(lambda process, line: roles.get(mine.get(int(process.name), line)))

    def deploy(self) -> None:
        if not COREDNS.exists():
            raise LabNotReady("vendor/coredns is missing, run make tools-coredns")

    def start(self, role: str) -> None:
        with self._log(role).open("ab") as output:
            child = subprocess.Popen(
                self.commands[role],
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.STDOUT,
                env=os.environ | {"ABR_LAB": "1"},  # as in the image
                start_new_session=True,  # it stays when our terminal closes
            )
        _children[child] = " ".join(self.commands[role])
        if role == "dns":  # or the first question of every gateway costs it two seconds
            self.wait(["dns"], self._no_dns)

    def _no_dns(self) -> list[str]:
        with socket.socket() as probe:
            refused = probe.connect_ex((str(self.lab.dns.loopback), self.lab.dns.loopback_port))
        return ["dns does not answer"] if refused else []

    def kill(self, role: str, number: Signals) -> None:
        for pid, (name, _) in self.processes().items():
            if name == role:
                os.kill(pid, number)

    def admin(self, domain: str, method: str, path: str, /, **body: object) -> dict[str, Any]:
        return ask(self._file(self.gateways[domain], "admin.sock"), method, path, **body)

    def client(self, domain: str, node: str, file: str, *argv: str) -> list[str]:
        there = self._file(self.gateways[domain], file)  # a domain has one folder here
        return [*ABR, "noc", *argv, "--config", str(there)]

    def read(self, role: str, name: str) -> Iterable[dict[str, Any]]:
        return jsonl.read(self._file(role, f"{name}.jsonl"))

    def last_words(self, role: str) -> str:
        lines = self._log(role).read_text(errors="replace").splitlines()
        return lines[-1] if lines else "it said nothing"

    def stop(self) -> None:
        for number in (Signals.SIGTERM, Signals.SIGKILL):
            for pid in self.processes():
                with suppress(ProcessLookupError):
                    os.kill(pid, number)
                    os.kill(pid, Signals.SIGCONT)  # a frozen one does not notice SIGTERM
            end = time.monotonic() + STOP
            while self.processes() and time.monotonic() < end:
                time.sleep(0.02)
        if left := self.processes():
            raise LabNotReady(f"{', '.join(role for role, _ in left.values())} did not stop")
