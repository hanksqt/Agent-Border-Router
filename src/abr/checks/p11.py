"""Phase 11: a ticket finds its capability. `python -m abr.checks.p11 claude` asks Claude."""

from __future__ import annotations

import asyncio
import json
import sys
from argparse import ArgumentParser
from collections.abc import Iterator
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Any

import yaml

from abr import ROOT, RUNS, jsonl
from abr.checks.common import local_tests, tested
from abr.checks.report import Check
from abr.config import load
from abr.noc import brain as brains

TICKETS = ROOT / "tests/data/tickets.yaml"
TIMES = 3  # Claude can give another answer to the same question
PRICE = 0.10, 0.50  # USD for a million tokens in and out, Claude Haiku 5.5 in December 2026

type Results = dict[str, dict[str, Any]]  # for each ticket: right, answers and reasons


async def evaluate(brain: brains.Brain, times: int) -> Results:
    """What a brain says to each ticket if everything in the catalog is on offer."""
    known = load(brains.CATALOG, brains.Catalog).capabilities
    offers = [brains.Offer(one.name, one.description, safe=False) for one in known]
    tickets = yaml.safe_load(TICKETS.read_text())

    async def ask_all() -> list[brains.Choice]:
        return [await brain.choose(one["ticket"], offers) for one in tickets.values()]

    rounds = await asyncio.gather(*(ask_all() for _ in range(times)))
    return {
        str(number): {
            "right": one["answer"],
            "answers": [str(said.offer.name) if said.offer else brains.NONE for said in choices],
            "reasons": [said.reason for said in choices],
        }
        for (number, one), *choices in zip(tickets.items(), *rounds, strict=True)
    }


def count(results: Results) -> str:
    marks = ([answer == one["right"] for answer in one["answers"]] for one in results.values())
    right = [sum(run) for run in zip(*marks, strict=True)]
    among = " to ".join(dict.fromkeys((str(min(right)), str(max(right)))))
    return f"{among} of {len(results)} right in {len(right)} run{'s' if len(right) > 1 else ''}"


def table(results: Results) -> Iterator[str]:
    for number, one in results.items():
        said = ("right" if answer == one["right"] else answer for answer in one["answers"])
        yield f"{number:>2}  {one['right']:<35}  {', '.join(said)}"


def summary(record: dict[str, Any]) -> str:
    last = " or ".join(dict.fromkeys(record["tickets"]["20"]["answers"]))
    return f"{count(record['tickets'])}, ticket 20 answered {last}, {record['usd']:.2f} USD"


def version() -> str:
    """Another one after every change of the prompt, the list or the tickets."""
    files = Path(brains.__file__), brains.CATALOG, TICKETS
    return sha256(b"".join(file.read_bytes() for file in files)).hexdigest()


def brain_claude() -> tuple[None, str]:
    files = sorted(RUNS.glob("*-brain-claude.json"))
    if not files:
        return None, "not asked yet, make brain-eval BRAIN=claude needs a key"
    record = json.loads(files[-1].read_text())
    old = "" if record["version"] == version() else ", but brain.py or its data have changed since"
    return None, summary(record) + old


def main(argv: list[str]) -> int:
    """Asks a brain about the 20 tickets. The answers of Claude go into a file in runs/."""
    parser = ArgumentParser(prog="brain-eval", description=main.__doc__)
    parser.add_argument("brain", choices=("scripted", "claude"))
    if parser.parse_args(argv).brain == "scripted":
        results = asyncio.run(evaluate(brains.ScriptedBrain(), 1))
        print(*table(results), count(results), sep="\n")
        return 0
    try:
        claude = brains.ClaudeBrain(brains.read_key(), brains.USAGE)
    except brains.NoKey as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    file = RUNS / f"{datetime.now(UTC):%Y%m%dT%H%M%SZ}-brain-claude.json"
    before = len(list(jsonl.read(brains.USAGE)))
    results = asyncio.run(evaluate(claude, TIMES))
    reasons = [reason for one in results.values() for reason in one["reasons"]]
    if lost := [reason for reason in reasons if reason.startswith(brains.NO_ANSWER)]:
        print(f"{len(lost)} of {len(reasons)} calls got no answer: {lost[0]}", file=sys.stderr)
        return 1
    calls = list(jsonl.read(brains.USAGE))[before:]
    tokens = (sum(one[kind] for one in calls) for kind in ("input_tokens", "output_tokens"))
    usd = sum(number * price / 1e6 for number, price in zip(tokens, PRICE, strict=True))
    record = {"version": version(), "model": brains.MODEL, "usd": usd, "tickets": results}
    RUNS.mkdir(exist_ok=True)
    file.write_text(json.dumps(record, indent=2) + "\n")
    print(*table(results), summary(record), f"written to {file}", sep="\n")
    return 0


shown = local_tests("test_ticket")

CHECKS: list[Check] = [
    (
        "brain.scripted",
        tested(
            "13 of 20, the same 13 as in Section 4.14",
            test_brain="the_data_is_that_of_the_spec the_stand_in_gets_the_13_of_the_spec",
        ),
    ),
    (
        "brain.choices",
        tested(
            "a capability without a route is not offered",
            test_brain="only_what_has_a_route_now_is_on_offer a_rule_without_a_route_gives_none",
        ),
    ),
    (
        "brain.outside_list",
        tested(
            "an invented name counts as none",
            test_brain="only_a_name_on_offer_counts without_a_whole_answer_nothing_is_chosen",
        ),
    ),
    (
        "brain.confirm",
        tested(
            "host.isolate waits for a yes, ioc.lookup does not",
            test_brain="what_changes_something_waits_for_a_yes a_safe_one_is_asked_at_once",
        ),
    ),
    (
        "brain.no_key",
        tested(
            "--brain claude without a key says what to do and exits with 2",
            test_brain="claude_needs_a_key_that_is_private the_key_never_shows",
        ),
    ),
    (
        "brain.end_to_end",
        shown("test_ticket", "test_ticket_12_reaches_agent_hub", "ticket 12 reaches agent-hub"),
    ),
    ("brain.claude", brain_claude),
]

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
