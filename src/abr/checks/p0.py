"""Phase 0: the laptop is ready, the outside tools are here, and private files stay private."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import platform
import re
import socket
import subprocess
import tarfile
from collections.abc import Iterable, Mapping
from pathlib import Path

from abr import ROOT
from abr.checks.report import Check

LAB = "abr"
LAB_NETWORK = "abr-mgmt"
LAB_SUBNET = "172.20.40.0/24"
SESSION_PORT = 61179
CONTAINERLAB = "0.83.0"
UV = "0.14.0"
PYTHON = "3.14.11"
SKILLS = (
    "spec-to-tickets executing-plans test-first ponytail bug-hunt diff-review "
    "receiving-code-review prove-it-works security-scan code-architecture app-security-review "
    "dataviz humanizer session-handoff caveman-compress plan-grill explain-codebase "
    "interview-prep technical-resume-builder linkedin-post-writer llm-wiki"
).split()


def sh(*argv: str) -> str:
    """Output of a command, or an empty string when it is missing or fails."""
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=60, cwd=ROOT)
    except FileNotFoundError:
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def find(pattern: str, text: str) -> str:
    match = re.search(pattern, text, re.M)
    return match.group(1) if match else ""


def other_labs(labels: Iterable[str]) -> list[str]:
    return sorted({name for name in labels if name} - {LAB})


def foreign_users(networks: Mapping[str, Iterable[str]], subnet: str) -> list[str]:
    """Names of the networks, except our own, that overlap the subnet."""
    wanted = ipaddress.ip_network(subnet)
    return sorted(
        name
        for name, subnets in networks.items()
        if name != LAB_NETWORK and any(wanted.overlaps(ipaddress.ip_network(s)) for s in subnets)
    )


def outside(range_text: str, port: int) -> bool:
    low, high = (int(n) for n in range_text.split())
    return not low <= port <= high


def lua_version(text: str) -> str:
    return find(r"(?:\+|with )Lua (\d[\d.]*\d)", text)


def cpus() -> tuple[bool, str]:
    n = os.cpu_count() or 0
    return n >= 4, f"{n} logical CPUs (need >= 4)"


def memory() -> tuple[bool, str]:
    text = Path("/proc/meminfo").read_text()
    total, free = (
        int(find(rf"^{key}:\s*(\d+)", text)) / 2**20 for key in ("MemTotal", "MemAvailable")
    )
    return free >= 5, f"{total:.1f} GiB, {free:.1f} GiB available (need >= 5)"


def kernel() -> tuple[bool, str]:
    release = platform.release()
    found = bool(sh("modinfo", "-n", "sch_netem"))
    return found, f"{release} {'with' if found else 'WITHOUT'} sch_netem"


def docker() -> tuple[bool, str]:
    version = sh("docker", "version", "--format", "{{.Server.Version}}")
    if not version:
        return False, "no Docker server answers"
    if "Docker Desktop" in sh("docker", "info", "--format", "{{.OperatingSystem}}"):
        return False, f"{version}, Docker Desktop, need Docker Engine inside WSL"
    return True, f"{version}, native engine"


def containerlab() -> tuple[bool, str]:
    version = find(r"version:\s*(\S+)", sh("containerlab", "version"))
    if version != CONTAINERLAB:
        return False, f"found {version or 'none'}, need {CONTAINERLAB}"
    member = "clab_admins" in sh("id", "-nG").split()
    return member, f"{version}, user {'in' if member else 'NOT in'} clab_admins"


def labs() -> tuple[bool, str]:
    names = other_labs(sh("docker", "ps", "--format", '{{.Label "containerlab"}}').splitlines())
    if names:
        return False, f"stop these from their own repos first: {' '.join(names)}"
    return True, "no other containerlab lab is running"


def subnet() -> tuple[bool, str]:
    ids = sh("docker", "network", "ls", "-q").split()
    networks = {
        net["Name"]: [c["Subnet"] for c in net["IPAM"]["Config"] or [] if "Subnet" in c]
        for net in json.loads(sh("docker", "network", "inspect", *ids) or "[]")
    }
    if LAB_NETWORK not in networks:  # our own bridge would show up as a route
        for route in json.loads(sh("ip", "-j", "route") or "[]"):
            if route["dst"] != "default":
                networks[f"route via {route['dev']}"] = [route["dst"]]
    users = foreign_users(networks, LAB_SUBNET)
    return not users, f"{LAB_SUBNET} is {'used by ' + ', '.join(users) if users else 'free'}"


def loopback() -> tuple[bool, str]:
    addresses = ("127.20.0.2", "127.66.1.10")
    for address in addresses:
        with socket.socket() as probe:
            probe.bind((address, 0))
    return True, f"{' and '.join(addresses)} can be bound"


def port() -> tuple[bool, str]:
    text = Path("/proc/sys/net/ipv4/ip_local_port_range").read_text()
    ok = outside(text, SESSION_PORT)
    where = f"ip_local_port_range {' '.join(text.split())}"
    return ok, f"{SESSION_PORT} is {'outside' if ok else 'INSIDE'} {where}"


def tshark() -> tuple[bool, str]:
    text = sh("tshark", "--version")
    version = find(r"^TShark \(Wireshark\) (\d+\.\d+\.\d+)", text)
    if not version:
        return False, "not found: sudo apt-get install -y tshark"
    if not lua_version(text):
        return False, f"{version} was built without Lua"
    if os.geteuid() == 0:  # TShark silently ignores Lua scripts for root
        return False, f"{version} with Lua, but the user is root"
    return True, f"{version} with Lua, user is not root"


def java() -> tuple[bool, str]:
    major = find(r"^\S+ (\d+)", sh("java", "--version"))
    if not major:
        return False, "not found: sudo apt-get install -y default-jre-headless"
    return int(major) >= 11, major  # TLC needs Java 11


def kramdown() -> tuple[bool, str]:
    version = find(r"kramdown-rfc (\S+)", sh("kramdown-rfc", "--version"))
    return bool(version), version or "not found: sudo apt-get install -y ruby-kramdown-rfc2629"


def tools() -> tuple[bool, str]:
    pins = dict(re.findall(r"^(\w+)=(\S+)$", (ROOT / "scripts/fetch-tools.sh").read_text(), re.M))
    archive, jar = ROOT / "vendor" / pins["COREDNS_TGZ"], ROOT / "vendor/tla2tools.jar"
    binary = ROOT / "vendor/coredns"
    if not (archive.exists() and jar.exists() and binary.exists()):
        return False, "run make tools"
    with tarfile.open(archive) as tar:
        member = tar.extractfile("coredns")
        packed = member.read() if member else b""
    same = {
        archive.name: sha256(archive.read_bytes()) == pins["COREDNS_SHA256"],
        jar.name: sha256(jar.read_bytes()) == pins["TLA_SHA256"],
        binary.name: binary.read_bytes() == packed,
    }
    wrong = [name for name, ok in same.items() if not ok]
    if wrong:
        return False, f"{' '.join(wrong)} differs from the pin, run make tools"
    coredns, tla = (find(r"/v([\d.]+)/", pins[k]) for k in ("COREDNS_URL", "TLA_URL"))
    return True, f"coredns {coredns} and tla2tools {tla} in vendor/, checksums match"


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def python() -> tuple[bool, str]:
    uv, version = find(r"^uv (\S+)", sh("uv", "--version")), platform.python_version()
    # --inexact: packages of the optional groups may be there or not
    done = subprocess.run(
        ["uv", "sync", "--locked", "--check", "--inexact"], capture_output=True, cwd=ROOT
    )
    clean = done.returncode == 0
    detail = f"uv {uv}, Python {version}, uv sync {'clean' if clean else 'NOT clean'}"
    return uv == UV and version == PYTHON and clean, detail


def claude_md() -> tuple[bool, str]:
    ignored = sh("git", "check-ignore", "-v", "CLAUDE.md").startswith(".gitignore:")
    tracked = bool(sh("git", "log", "--all", "--oneline", "--", "CLAUDE.md")) or bool(
        sh("git", "ls-files", "CLAUDE.md")
    )
    return ignored and not tracked, (
        f"CLAUDE.md is {'ignored' if ignored else 'NOT ignored'} "
        f"and {'TRACKED' if tracked else 'not tracked'}"
    )


def private() -> tuple[bool, str]:
    paths = (".secrets/x", "run/x", "runs/x", "vendor/x")
    ignored = sh("git", "check-ignore", *paths).split()
    missing = [p for p in paths if p not in ignored]
    if missing:
        return False, f"{' '.join(missing)} NOT ignored"
    return True, f"{', '.join(paths[:-1])} and {paths[-1]} are ignored"


def skills() -> tuple[None, str]:
    home = Path.home() / ".claude"
    found = {
        path.parent.name
        for folder in (home / "skills", home / "plugins/synced")
        for path in folder.rglob("SKILL.md")
    }
    missing = [name for name in SKILLS if name not in found]
    return None, (
        f"{len(SKILLS) - len(missing)} of the skills of Section 0.2 found, "
        f"missing: {' '.join(missing) or 'none'}"
    )


CHECKS: list[Check] = [
    ("machine.cpus", cpus),
    ("machine.memory", memory),
    ("kernel", kernel),
    ("docker", docker),
    ("containerlab", containerlab),
    ("labs.other", labs),
    ("subnet", subnet),
    ("loopback", loopback),
    ("port", port),
    ("tshark", tshark),
    ("java", java),
    ("kramdown-rfc", kramdown),
    ("tools", tools),
    ("python", python),
    ("git.claude_md", claude_md),
    ("git.private", private),
    ("skills", skills),
]
