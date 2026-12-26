"""A ticket and the agent that it reaches, with all five domains (Section 4.14)."""

import subprocess

import yaml
from labs import own_lab

from abr import ROOT


def test_ticket_12_reaches_agent_hub(tmp_path):
    ticket = yaml.safe_load((ROOT / "tests/data/tickets.yaml").read_text())[12]["ticket"]
    with own_lab(tmp_path) as lab:
        lab.up()
        command = lab.noc("ticket", ticket)
        done = subprocess.run(command, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        assert (done.returncode, done.stderr) == (0, "")
        assert done.stdout.startswith("choice:       secops.example/ioc.lookup\n")
        assert done.stdout.endswith("state:        completed\nanswer:       done by agent-hub\n")
        assert len(list(lab.read("agent-hub", "executions"))) == 1
