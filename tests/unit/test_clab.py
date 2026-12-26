"""The lab in containers as far as it goes without Docker: who is there, and whose lab it is."""

import json
import os
import subprocess
import sys

import pytest
from typer.testing import CliRunner

from abr import LabNotReady
from abr.cli import app
from abr.lab import clab, gen
from abr.lab.clab import ClabBackend, renew

ID = "272d4ebcc767c483425c1a3e6c4f3f688b5dffb643a152a2022a2308b93815{:02x}"
OTHER = "/home/somebody/Agent-Border-Router/lab/abr.clab.yml"


@pytest.fixture
def docker(tmp_path, monkeypatch):
    """Programs with the names of the real ones. They write down how they are called."""
    topology = tmp_path / "lab/abr.clab.yml"
    topology.parent.mkdir()
    topology.write_text(clab.TOPOLOGY.read_text())
    monkeypatch.setattr(clab, "TOPOLOGY", topology)
    folder = tmp_path / "bin"
    folder.mkdir()
    for name in ("docker", "containerlab", "editcap"):
        program = folder / name
        program.write_text(f"""#!/bin/sh
echo "{name} $*" >> {folder}/calls
case "$*" in "ps --all"*) ;; ps*) grep " running " {folder}/docker-ps; exit 0;; esac
if [ -f {folder}/{name}-$1 ]; then cat {folder}/{name}-$1; exit 0; fi
for call in "$1" "$1$2"; do
    if [ -f {folder}/{name}-$call-fails ]; then cat {folder}/{name}-$call-fails >&2; exit 1; fi
done
""")
        program.chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}:{os.environ['PATH']}")
    return folder


def calls(folder):
    file = folder / "calls"
    return [line.split()[:2] for line in file.read_text().splitlines()] if file.exists() else []


def containers(folder, state="running", topology=None, nodes=None):
    file = topology or clab.TOPOLOGY
    lines = [f"{ID.format(n)} {node} {state} {file}\n" for n, node in enumerate(nodes or NODES)]
    (folder / "docker-ps").write_text("".join(lines))


NODES = ["inet", "dns", *(f"gw-{name}" for name in ("noc", "east", "west", "hub", "rogue"))]
NODES += ["noc-ops", *(f"agent-{name}" for name in ("east", "west", "hub", "rogue"))]


@pytest.fixture
def lab(docker, tmp_path):
    run = tmp_path / "run"
    gen.generate(gen.FILE, run)
    return ClabBackend(gen.FILE, run)


def test_a_new_lab(docker, lab):
    (docker / "docker-image").touch()
    (docker / "docker-ps").touch()
    lab.deploy()
    assert calls(docker) == [["docker", "ps"], ["docker", "image"], ["containerlab", "deploy"]]
    assert lab.containers == {}
    assert set(lab.states().values()) == {"stopped"}


def test_the_command_lines_of_both_clients(lab):
    assert lab.noc("load", "x/y")[:3] == ["docker", "exec", "clab-abr-noc-ops"]
    assert lab.noc("load", "x/y")[-2:] == ["--config", "/etc/abr/client.yaml"]
    straight = lab.straight("load", "x/y")
    assert straight[:3] == ["docker", "exec", "clab-abr-gw-east"]
    assert straight[-3:] == ["--straight", "--config", "/etc/abr/straight.yaml"]


def test_what_a_record_says_about_the_programs(docker, lab):
    (docker / "docker-version").write_text("29.10.2\n")
    (docker / "containerlab-version").write_text("0.83.0\n")
    assert lab.versions() == {"docker": "29.10.2", "containerlab": "0.83.0"}


def test_a_lab_that_is_there(docker, lab):
    containers(docker)
    lab.deploy()
    assert calls(docker) == [["docker", "ps"]]
    assert sorted(lab.containers.values()) == sorted(NODES)
    assert ID.format(0) in lab.containers


@pytest.mark.parametrize(
    "there",
    [{"state": "exited"}, {"nodes": NODES[:-1]}],
    ids=["after a restart of WSL", "after half a deploy"],
)
def test_a_lab_that_is_broken_is_made_again(docker, lab, there):
    """A container that was started again has lost its links, so only a new one is any good."""
    containers(docker, **there)
    (docker / "docker-image").touch()
    lab.deploy()
    assert calls(docker)[-1] == ["containerlab", "deploy"]
    assert "--reconfigure" in (docker / "calls").read_text().splitlines()[-1]


def test_without_the_image(docker, lab):
    (docker / "docker-ps").touch()
    (docker / "docker-image-fails").write_text("Error: No such image: abr-node:0.1")
    with pytest.raises(LabNotReady, match="there is no image abr-node:0.1, run make image"):
        lab.deploy()
    assert ["containerlab", "deploy"] not in calls(docker)


@pytest.mark.parametrize("state", ["running", "exited"])
def test_the_lab_of_another_copy_is_left_alone(docker, lab, state):
    """Two labs cannot have the same name, and a deploy would destroy the first one."""
    containers(docker, state, topology=OTHER)
    for use in (lab.deploy, lab.down, lab.states):
        with pytest.raises(LabNotReady, match=f"{OTHER} has a lab with this name"):
            use()
    assert {tuple(call) for call in calls(docker)} == {("docker", "ps")}


def test_docker_that_does_not_answer(docker, lab):
    why = "failed to connect to the docker API at unix:///nonexistent.sock"
    (docker / "docker-ps-fails").write_text(why)
    with pytest.raises(LabNotReady, match=f"docker ps: {why}"):
        lab.states()


def test_no_docker_at_all(lab, monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(LabNotReady, match="docker is not installed"):
        lab.states()


def test_containerlab_that_fails(docker, lab):
    (docker / "docker-ps").touch()
    (docker / "docker-image").touch()
    (docker / "containerlab-deploy-fails").write_text("15:04 INFO a\n15:04 ERROR no space left")
    with pytest.raises(LabNotReady, match="containerlab deploy: 15:04 ERROR no space left"):
        lab.deploy()


def test_a_capture_that_cannot_begin(docker, lab, tmp_path):
    """All other calls of docker exec work."""
    why = "tcpdump: eth1: No such device exists"
    (docker / "docker-exec--interactive-fails").write_text(f"a warning\n{why}\n")
    with pytest.raises(LabNotReady, match=f"docker exec: {why}"), lab.capture(tmp_path / "x"):
        pytest.fail("nobody records")
    assert not (tmp_path / "x").exists()


def test_a_capture_that_nobody_could_finish(docker, lab, tmp_path, monkeypatch):
    """It is said before the recording, and not after it."""
    (docker / "editcap").unlink()
    monkeypatch.setenv("PATH", str(docker))
    with pytest.raises(LabNotReady, match="editcap is not installed"), lab.capture(tmp_path / "x"):
        pytest.fail("the recording would be lost")
    assert calls(docker) == []


# run/ belongs to both labs


def test_no_new_keys_while_the_containers_use_the_old_ones(docker, tmp_path):
    containers(docker)
    with pytest.raises(ValueError, match="stop it first: abr lab down --backend clab"):
        renew(gen.FILE, tmp_path / "run")
    assert not (tmp_path / "run").exists()


@pytest.mark.parametrize("nobody", ["no containers", "no docker", "exited"])
def test_new_keys_when_no_container_runs(docker, tmp_path, monkeypatch, nobody):
    match nobody:
        case "no containers":
            (docker / "docker-ps").touch()
        case "no docker":
            (docker / "docker-ps-fails").write_text("failed to connect to the docker API")
        case "exited":
            containers(docker, state="exited")
    assert len(renew(gen.FILE, tmp_path / "run").domains) == 5
    assert (tmp_path / "run/lab/lab.yaml").exists()


def test_the_other_copy_has_its_own_files(docker, tmp_path):
    containers(docker, topology=OTHER)
    renew(gen.FILE, tmp_path / "run")
    assert (tmp_path / "run/lab/lab.yaml").exists()


def test_a_folder_that_no_container_uses(docker, tmp_path):
    containers(docker)
    renew(gen.FILE, tmp_path / "another/run")
    assert (tmp_path / "another/run/lab/lab.yaml").exists()


def test_the_command_says_who_uses_the_files(docker, monkeypatch, tmp_path):
    monkeypatch.setattr(gen, "RUN", tmp_path / "run")
    containers(docker)
    done = CliRunner().invoke(app, ["lab", "gen"])
    why = "the lab is running, stop it first: abr lab down --backend clab"
    assert (done.exit_code, done.stderr) == (1, f"error: {why}\n")


# What containerlab needs


def test_every_bind_path_is_there(tmp_path):
    """Or containerlab refuses to deploy."""
    gen.generate(gen.FILE, tmp_path / "run")
    assert sorted(one.name for one in (tmp_path / "run/lab/nodes").iterdir()) == sorted(NODES)
    secrets = tmp_path / ".secrets"
    assert secrets.stat().st_mode & 0o777 == 0o700
    (secrets / "key").write_text("stays")
    gen.generate(gen.FILE, tmp_path / "run")
    assert (secrets / "key").read_text() == "stays"


def test_the_program_that_asks_a_gateway_inside(tmp_path):
    """Nobody can take its error for an answer."""
    question = [str(tmp_path / "admin.sock"), "GET", "/summary", "{}"]
    argv = [sys.executable, "-P", "-m", "abr.ask", *question]
    said = json.loads(subprocess.run(argv, capture_output=True, check=True).stdout)
    assert list(said) == ["failed"]
    assert f"no gateway answers at {tmp_path}/admin.sock" in said["failed"]
