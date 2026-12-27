"""REPORT.md, its chart and the results in the README, made from run records (Section 7.6).

Nobody types a number here. All numbers in the two texts below are names in braces, and `cells`
takes them from the records.
"""

from __future__ import annotations

import json
import math
import re
import subprocess
from bisect import bisect_right
from collections.abc import Callable, Iterable, Sequence
from functools import cache
from pathlib import Path
from statistics import median
from typing import NamedTuple

from abr import ROOT, jsonl
from abr.config import load
from abr.lab.backend import CORRECTED
from abr.lab.scenarios import FAULT_AFTER, FILE, Record, Scenario, Scenarios, value_of, verdict

ENOUGH = 5  # runs of every scenario
GROUPS = "faults", "attacks", "baselines"
REPORT, README, CHART = "REPORT.md", "README.md", "docs/img/baselines.svg"

# What can change a number. Scenarios are compared for themselves, and the others have no part in a
# run. cli.py only hands on options, and all of them are in the record
CODE = ["src", "lab", "uv.lock"]
CODE += [
    f":!{name}"
    for name in (
        *("lab/scenarios.yaml", "lab/catalog.yaml", "src/abr/checks", "src/abr/cli.py"),
        *("src/abr/lab/report.py", "src/abr/noc/brain.py"),
    )
]

TEXT = """\
# Results

`make report` writes this file, the chart and the results in the README from the records of \
scenario runs. Nobody types a number into them.

Every scenario ran at least {enough} times in containers. A cell is the median of all its runs \
that count. If they differ, the lowest and the highest follow in brackets. The limits were there \
before the runs: [lab/scenarios.yaml](lab/scenarios.yaml) has them, and Section 7.6 of \
[PROJECT_SPEC.md](PROJECT_SPEC.md) says how each number is measured.

## Computer and runs

{facts}
{left_out}## A partner breaks

noc sends {rate} requests per second for {seconds} s to a capability that east and west offer, and \
the agent works {work} s on each. {fault_after} s after the first one, something breaks at east \
or on the way to it. The clock starts before the command that breaks it, so the times include \
`docker exec`. "Unknown" means that the agent may have done the work and nobody can say.

{broken}
- In F6 and F7 the agent works {long_work} s on each request. What F7 asks for may be done twice, \
so gw-noc asked another provider when it got no answer, for {asked_again} requests.
- F8 begins {tasks} tasks per second, and each has a second message {pause} s after the first. \
Tasks that began before the cut stay with agent-east, now over hub: it answered {followed} second \
messages, and agent-west {strayed}.

Nothing breaks, but the line is bad for {minute} s. N1 has {n1_rate} requests per second and N3 \
has {n3_rate}:

{lines}
The same faults while nobody asks for anything. Only probes and keepalives can notice them:

{idle}
## With and without routing

agent-east is killed as in F1, and this time the requests go on for {long} s.

![Failed requests over time]({chart})

{baselines}
B1 and B2 are emulated, they are no measurements of a product. The gateways are the same, but all \
ABRP sessions are closed, and gw-noc gets the next hop from somewhere else. B1 stands for a fixed \
URL. B2 stands for a directory whose operator takes the dead provider out {corrected} s after the \
fault. gw-noc reads it with the first request, {fault_after} s before the fault, and keeps the \
answer for {ttl} s, so the outage depends on how old that answer is. A client that tries the \
second provider of the list by itself would do better than B2.

## A partner lies

rogue is a partner of noc and hub, and wants the requests of noc. Each run has {hundred} of them. \
The numbers say how many agent-rogue answered, and for H2b, H3 and H3b how many gw-rogue read on \
their way to the right agent. From column to column gw-noc checks more, and the last one is ABRP \
as it is. I did not run what has a dash.

{attacks}
{questions}
## Never twice, never late

In D1 and D2 gw-east is killed while agent-east works {long_work} s on each change. In D3 the link \
between noc and east is cut for {cut} s, at {d3_rate} requests per second.

{twice}
- D1-naive: gw-noc had no answer and sent the change again, so agent-west did what agent-east had \
already begun.
- D2: gw-east is back after {back} s, and the client asks through it what became of the changes. \
An answer only counts as settled if the log of the agent says the same.
- D3-no-limit: when the link came back, TCP delivered requests that the client had long given up. \
The last one began {delay} after it was sent.
- D3 and D3-no-limit: how many outcomes are unknown depends on how many connections to gw-east \
were open when the link was cut. A new connection does not get through, so nothing was sent on it, \
and gw-noc tries hub.
- In the other {others} runs with changes, {all_twice} ran twice and {all_late} began too late.

## What it costs

east and west announce {many} more capabilities at the same moment:

{converged}
{three_hundred} requests that need no work, {rate} per second:

{ways}
## What these numbers do not say

- Everything ran on one computer, with one kernel and one clock. Real domains are farther apart, \
and their clocks differ.
- Every domain has one gateway. If gw-noc dies, nobody takes over.
- The agents only wait for a given time. A real one is slower, and its answers are longer.
- rogue does what Section 4.16 of the specification describes. Another attacker may know something \
better, and Section 3.24 lists what ABRP does not stop.
- The numbers are for this load. I did not look for the load at which a gateway gives up.
"""

HEADLINE = """\
- The agent of a partner dies: {f1_failed} of {f1_requests} requests fail, and after {f1_reroute} \
another company answers.
- A partner claims a route that is not theirs: without checks they get {h1_off} of {hundred} \
requests, and with signed grants {h1}.
- A gateway dies while an agent works on changes: {d1_naive} of them run twice if everything is \
sent again, and {d1} with ABRP.

![Failed requests over time]({chart})
"""

RESULTS = """\
Medians of at least {enough} runs in containers, with the lowest and the highest in brackets. All \
five domains shared one computer ({machine}). [REPORT.md](REPORT.md) explains every row and says \
what these numbers do not show.

A partner breaks while noc sends requests:

{broken}
The agent of a partner dies, with routing and without it. B1 and B2 are emulated:

{baselines}
A partner lies. How many of {hundred} requests they answer, or read in H2b, H3 and H3b:

{attacks}
A gateway dies or a link is cut in the middle of changes:

{twice}
What it costs:

{converged}
{ways}"""


class Results(NamedTuple):
    runs: dict[str, list[Record]]  # those that count, by scenario
    left_out: list[Record]  # of the same code, but something went wrong
    folder: Path

    def counted(self) -> list[Record]:
        return [one for runs in self.runs.values() for one in runs]


# Which runs


def same_code(commit: str | None, root: Path = ROOT) -> bool:
    """Whether nothing has changed since this commit that can change a number.

    Git knows no commit that ends with `-dirty`, so these are never the same.
    """
    command = ["git", "-C", str(root), "diff", "--quiet", str(commit), "--", *CODE]
    return subprocess.run(command, capture_output=True).returncode == 0


def _still_asked(record: Record, scenario: Scenario) -> bool:
    """The parameters and the limits of this run are those that the scenario has now."""
    now = json.loads(scenario.model_dump_json(exclude={"title"}))
    then = record["parameters"] | record
    return all(then.get(name) == value for name, value in now.items())


def collect(folder: Path, first: str = "", last: str = "~") -> Results:
    """All runs in containers of the code that is here now, also those that missed a limit.

    A name of a run begins with its time, so `first` and `last` are a period.
    """
    book = load(FILE, Scenarios)
    same = cache(same_code)
    chosen = {name: one for group in GROUPS for name, one, _ in book.choose([], group)}
    runs: dict[str, list[Record]] = {name: [] for name in chosen}
    left_out: list[Record] = []
    for file in sorted(folder.glob("*-clab-*/run.json")):
        if first <= file.parent.name <= last:
            record: Record = json.loads(file.read_text())
            name = record["scenario"]
            if name in chosen and _still_asked(record, chosen[name]) and same(record["commit"]):
                (left_out if record["problems"] else runs[name]).append(record)
    if few := [f"{name} {len(found)}" for name, found in runs.items() if len(found) < ENOUGH]:
        how = "make scenarios BACKEND=clab N=5, for each GROUP of faults, attacks and baselines"
        why = f"every scenario needs {ENOUGH} runs with the code of now"
        raise ValueError(f"{why}, and there are: {', '.join(few)}\n{how}")
    return Results(runs, left_out, folder)


# Words and tables

type Runs = Sequence[Record]
type Cell = Callable[[Runs], str]


def spread(runs: Runs, name: str, form: str = "{:,g}", unit: str = "", scale: float = 1) -> str:
    """The median, and the lowest and the highest in brackets if they are not the same."""
    found = [value_of(one["metrics"], name) for one in runs]
    values = sorted(math.inf if value is None else value * scale for value in found)
    low, middle, high = (
        "never" if math.isinf(value) else form.format(value)
        for value in (values[0], median(values), values[-1])
    )
    text = middle if middle == "never" else middle + unit
    return text if low == high else f"{text} ({low} to {high})"


def count(name: str) -> Cell:
    return lambda runs: spread(runs, name)


def time_of(name: str, digits: int = 2, unit: str = " s", scale: float = 1) -> Cell:
    return lambda runs: spread(runs, name, f"{{:.{digits}f}}", unit, scale)


def title(runs: Runs) -> str:
    text: str = runs[-1]["parameters"]["title"]
    return text


def failed(runs: Runs) -> str:
    return f"{spread(runs, 'failed')} of {spread(runs, 'requests')}"


def path(runs: Runs) -> str:
    return " or ".join(sorted({one["metrics"]["path"] or "none" for one in runs}))


LIMITS = {
    "failed": "{:g} failed",
    "recovered": "{:g} answered again",
    "reroute": "{:g} s",
    "control_reroute": "{:g} s",
    "converged": "{:g} s",
    "lost": "{:g} lost",
    "slower": "{:g} s longer",
}


def limit(runs: Runs) -> str:
    at_most = runs[-1]["at_most"].items()
    words = [LIMITS[name].format(value) for name, value in at_most if name in LIMITS]
    return ", ".join(words) or "none"


def kept(runs: Runs) -> str:
    return f"{sum(verdict(one)[0] for one in runs)} of {len(runs)}"


def refused(runs: Runs) -> str:
    reasons = sorted({f"`{why}`" for one in runs for why in one["metrics"]["refused"]})
    return ", ".join(reasons) or "nothing"


def table(head: str, rows: Iterable[Sequence[str]]) -> str:
    """The names of the columns with a bar between them, and the rows."""
    lines = [head.split("|"), ["---"] * len(head.split("|")), *rows]
    return "".join(f"| {' | '.join(line)} |\n" for line in lines)


# The numbers


def cells(results: Results) -> dict[str, str]:
    """What the names in the two texts stand for."""
    runs = results.runs

    def rows(names: str, *of: Cell) -> list[list[str]]:
        return [[name, *(cell(runs[name]) for cell in of)] for name in names.split()]

    def given(name: str, parameter: str) -> str:
        return f"{runs[name][-1]['parameters'][parameter]:,g}"

    unsafe = [one for one in results.counted() if not one["parameters"]["safe"]]
    normal = [one for one in unsafe if one["scenario"] not in ("D1-naive", "D3-no-limit")]
    noc = runs["B2"][-1]["parameters"]["switches"]["noc.example"]
    slower = time_of("slower", 0, " ms", 1000)
    return {
        "enough": str(ENOUGH),
        "facts": table("What|Which", _facts(results)),
        "machine": " or ".join(MACHINE.format(**one) for one in _machines(results)),
        "left_out": _left_out(results),
        "chart": CHART,
        "fault_after": f"{FAULT_AFTER:g}",
        "corrected": f"{CORRECTED:g}",
        "ttl": f"{noc['directory_ttl']:g}",
        "rate": given("F1", "rate"),
        "seconds": given("F1", "seconds"),
        "minute": f"{runs['N1'][-1]['parameters']['seconds'] - FAULT_AFTER:g}",
        "long": given("B0", "seconds"),
        "work": given("F1", "work"),
        "long_work": given("D1", "work"),
        "tasks": given("F8", "rate"),
        "pause": given("F8", "pause"),
        "n1_rate": given("N1", "rate"),
        "n3_rate": given("N3", "rate"),
        "d3_rate": given("D3", "rate"),
        "back": given("D2", "heal_after"),
        "cut": given("D3", "heal_after"),
        "hundred": spread(runs["H0"], "requests"),
        "three_hundred": spread(runs["C2-two"], "requests"),
        "many": spread(runs["C1"], "learned"),
        "asked_again": spread(runs["F7"], "asked_again"),
        "followed": spread(runs["F8"], "followed.agent-east"),
        "strayed": spread(runs["F8"], "followed.agent-west"),
        "delay": time_of("delay", 1)(runs["D3-no-limit"]),
        "others": str(len(normal)),
        "all_twice": str(sum(one["metrics"]["twice"] for one in normal)),
        "all_late": str(sum(one["metrics"]["late"] for one in normal)),
        "broken": table(
            "ID|What breaks|Failed|Unknown|Good answers again after|Path then|Limit|Within it",
            rows(
                "F1 F2 F3 F4 F5 N2 F6 F7 F8",
                *(title, failed, count("unknown"), time_of("reroute"), path, limit, kept),
            ),
        ),
        "lines": table(
            "ID|What is bad|Failed|Sessions lost|Median request takes longer by|Limit|Within it",
            rows("N1 N3", title, failed, count("lost"), slower, limit, kept),
        ),
        "idle": table(
            "ID|What breaks|Route changed after|Limit|Within it",
            rows(
                "F1-idle F2-idle F3-idle F4-idle F5-idle",
                *(title, time_of("control_reroute"), limit, kept),
            ),
        ),
        "baselines": table(
            "ID|What happens|Failed|Good answers again after|Limit|Within it",
            rows("B0 B1 B2", title, failed, time_of("reroute"), limit, kept),
        ),
        "attacks": table(
            "ID|What rogue does|Nothing checked|Grants|Grants and paths|Leaks, too|Refused as",
            _attacks(runs),
        ),
        "questions": table(
            "ID|Question|Answer|Within the limits",
            [
                [
                    "H4",
                    "hub keeps to itself that a route is gone. How long does noc believe in it?",
                    f"{time_of('control_reroute')(runs['H4'])}, limit {limit(runs['H4'])}",
                    kept(runs["H4"]),
                ],
                [
                    "H5",
                    "hub checks nothing and believes rogue. How many requests does rogue get?",
                    f"{spread(runs['H5'], 'by.agent-rogue')}. If hub chooses again as an IP router"
                    f" does, {spread(runs['H5-ip'], 'by.agent-rogue')}",
                    kept([*runs["H5"], *runs["H5-ip"]]),
                ],
                [
                    "H6",
                    "noc checks no signature, but takes only names of rogue from rogue. How many"
                    " requests does H1 get?",
                    f"{spread(runs['H6'], 'by.agent-rogue')}, {refused(runs['H6'])}",
                    kept(runs["H6"]),
                ],
                [
                    "H7",
                    "hub changes the card of the agent on its way. How many requests are sent?",
                    f"{spread(runs['H7'], 'requests')}, {refused(runs['H7'])}",
                    kept(runs["H7"]),
                ],
            ],
        ),
        "twice": table(
            "ID|What happens|Unknown|Settled|Ran twice|Began too late|Refused as too late|"
            "Within the limits",
            rows(
                "D1-naive D1 D2 D3-no-limit D3",
                *(title, *map(count, ("unknown", "settled", "twice", "late", "too_late")), kept),
            ),
        ),
        "converged": table(
            "ID|All at gw-noc after|Sessions lost|Memory of gw-hub|CPU of gw-hub afterwards|"
            "Limit|Within it",
            rows(
                "C1",
                *(time_of("converged"), count("lost"), time_of("memory", 0, " MiB")),
                *(time_of("cpu", 1, " percent of a core"), limit, kept),
            ),
        ),
        "ways": table(
            "ID|Which way|Median|99th percentile|Within the limits",
            rows(
                "C2-straight C2-two C2-three",
                *(title, time_of("median", 1, " ms"), time_of("p99", 1, " ms"), kept),
            ),
        ),
        "f1_failed": spread(runs["F1"], "failed"),
        "f1_requests": spread(runs["F1"], "requests"),
        "f1_reroute": time_of("reroute")(runs["F1"]),
        "h1_off": spread(runs["H1-off"], "by.agent-rogue"),
        "h1": spread(runs["H1"], "by.agent-rogue"),
        "d1_naive": spread(runs["D1-naive"], "twice"),
        "d1": spread(runs["D1"], "twice"),
    }


MACHINE = "{cpu}, {cpus} CPUs, {memory_gib} GiB, Linux {kernel}, Python {python}, Docker {docker},"
MACHINE += " containerlab {containerlab}"


def _machines(results: Results) -> Iterable[Record]:
    return {json.dumps(run["machine"]): run["machine"] for run in results.counted()}.values()


def _facts(results: Results) -> list[tuple[str, str]]:
    counted, all_runs = results.counted(), [*results.counted(), *results.left_out]
    names = sorted(one["run"] for one in all_runs)  # they begin with the time
    facts = []
    for one in _machines(results):
        facts += [
            ("Computer", f"{one['cpu']}, {one['cpus']} CPUs, {one['memory_gib']} GiB of memory"),
            ("Kernel", one["kernel"]),
            ("Python", one["python"]),
            ("Docker", one["docker"]),
            ("containerlab", one["containerlab"]),
        ]
    commits = sorted({f"`{run['commit'][:7]}`" for run in counted})
    return [
        *facts,
        ("Commit", ", ".join(commits)),
        ("Runs that count", f"{len(counted)} of {len(names)}"),
        ("First and last run", f"`{names[0]}`, `{names[-1]}`"),
    ]


def _left_out(results: Results) -> str:
    if not results.left_out:
        return ""
    lines = [f"- {one['scenario']}: {', '.join(one['problems'])}\n" for one in results.left_out]
    return f"These runs do not count, and each was done again:\n\n{''.join(lines)}\n"


def _attacks(runs: dict[str, list[Record]]) -> Iterable[list[str]]:
    for name in ("H0", "H1", "H1b", "H2", "H2c", "H2b", "H3", "H3b"):
        reads = "seen" if name in ("H2b", "H3", "H3b") else "by.agent-rogue"
        found = [runs.get(name + mode) for mode in ("-off", "-origin", "-path", "")]
        numbers = [spread(one, reads) if one else "-" for one in found]
        yield [name, title(runs[name]), *numbers, refused(runs[name])]


# The chart: failed requests over time

SVG = """\
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 780 372" width="780" height="372" role="img" \
aria-labelledby="title" font-family="system-ui, -apple-system, 'Segoe UI', sans-serif" \
font-size="12" fill="#666666">
<title id="title">{summary}</title>
<style>
@media (prefers-color-scheme: dark) {{
[fill="#666666"] {{ fill: #9198a1 }}
[fill="#191919"] {{ fill: #e6edf3 }}
[fill="#ffffff"] {{ fill: #0d1117 }}
[stroke="#ffffff"] {{ stroke: #0d1117 }}
[stroke="#d0d7de"] {{ stroke: #30363d }}
[stroke="#e7e7e7"] {{ stroke: #21262d }}
[stroke="#c2c2c2"] {{ stroke: #6e7681 }}
}}
</style>
<rect x="0.5" y="0.5" width="779" height="371" rx="10" fill="#ffffff" stroke="#d0d7de"/>
<text x="56" y="28" font-size="16" font-weight="600" fill="#191919">Failed requests after the \
agent of a partner dies</text>
<text x="56" y="48">{rate} requests per second, and the agent dies at 0 s. Medians, shaded from \
the lowest run to the highest.</text>
{axes}
<text x="306" y="360" text-anchor="middle">seconds</text>
{lines}
</svg>
"""
LEFT, RIGHT, TOP, BOTTOM = 56, 556, 76, 320  # of the plot
GRID, AXIS = "#e7e7e7", "#c2c2c2"
WAYS = {  # validated for color-blind readers, and every line has its name at its end
    "B0": ("ABRP", "#257de0", ""),
    "B1": ("Fixed partner", "#f47230", ""),
    # Dashed, because until the entry is too old it lies on the line of the fixed partner
    "B2": ("Directory entry, kept for {ttl} s", "#00b894", ' stroke-dasharray="7 7"'),
}
EVERY = 0.5  # seconds between two points of a line


def chart(results: Results, ttl: str) -> str:
    plan = results.runs["B0"][-1]["parameters"]
    times = [EVERY * n - FAULT_AFTER for n in range(round(plan["seconds"] / EVERY) + 1)]
    curves = {name: _failures(results, name, times) for name in WAYS}
    most = max(1, *(curve[-1][2] for curve in curves.values()))
    step = next(n * 10**e for e in range(9) for n in (1, 2, 5) if n * 10**e * 5 >= most)

    def x(time: float) -> str:
        return f"{LEFT + (time + FAULT_AFTER) / plan['seconds'] * (RIGHT - LEFT):.1f}"

    def y(number: float) -> str:
        return f"{BOTTOM - number / most * (BOTTOM - TOP):.1f}"

    axes = []
    for number in range(0, int(most) + 1, step):
        axes += [
            f'<path d="M{LEFT} {y(number)}H{RIGHT}" stroke="{GRID if number else AXIS}"/>',
            f'<text x="48" y="{y(number)}" dy="4" text-anchor="end">{number:,}</text>',
        ]
    for time in range(0, int(times[-1]) + 1, 10):
        axes.append(f'<text x="{x(time)}" y="340" text-anchor="middle">{time}</text>')

    lines, said = [], []
    for name, (words, color, dashes) in WAYS.items():
        low, middle, high = (
            [f"{x(time)},{y(point[part])}" for time, point in zip(times, curves[name], strict=True)]
            for part in range(3)
        )
        words, at = words.format(ttl=ttl), y(curves[name][-1][1])
        said.append(f"{words}: {failed(results.runs[name])} failed")
        lines += [
            f'<polygon points="{" ".join(low + high[::-1])}" fill="{color}" opacity="0.15"/>',
            f'<polyline points="{" ".join(middle)}" fill="none" stroke="{color}"'
            f' stroke-width="2" stroke-linejoin="round"{dashes}/>',
            f'<circle cx="{RIGHT}" cy="{at}" r="5" fill="{color}" stroke="#ffffff"'
            ' stroke-width="2"/>',
            f'<text x="570" y="{at}" dy="-1" font-weight="600" fill="#191919">{words}</text>',
            f'<text x="570" y="{at}" dy="15">{failed(results.runs[name])} failed</text>',
        ]
    return SVG.format(
        summary=". ".join(said),
        rate=f"{plan['rate']:g}",
        axes="\n".join(axes),
        lines="\n".join(lines),
    )


def _failures(results: Results, name: str, times: Sequence[float]) -> list[tuple[float, ...]]:
    """How many of the requests until then failed: in the best, the median and the worst run."""
    runs = []
    for one in results.runs[name]:
        lines = jsonl.read(results.folder / one["run"] / "requests.jsonl")
        sent = sorted(line["sent"] - one["t0"] for line in lines if line["error"])
        runs.append([bisect_right(sent, time) for time in times])
    return [(min(now), median(now), max(now)) for now in zip(*runs, strict=True)]


# The files


def period(root: Path) -> tuple[str, str]:
    """The first and the last run that the report here is made of.

    Other runs come later, and one for a demo must not make the report wrong.
    """
    line = r"^\| First and last run \| `(\S+)`, `(\S+)` \|$"
    if not (found := re.search(line, _old(root, REPORT), re.M)):
        raise ValueError(f"{REPORT} does not name its runs, run make report")
    return found[1], found[2]


def build(results: Results, root: Path) -> dict[str, str]:
    """What the three files have to say. Of the README only two parts are written here."""
    numbers = cells(results)
    readme = _old(root, README)
    for name, text in {"headline": HEADLINE, "results": RESULTS}.items():
        begin, end = f"<!-- {name}, written by make report -->\n", f"<!-- end of {name} -->\n"
        before, _, rest = readme.partition(begin)
        _, found, after = rest.partition(end)
        if not found:
            raise ValueError(f"{README} has no place for the {name}: {begin}{end}".strip())
        readme = f"{before}{begin}\n{text.format(**numbers)}\n{end}{after}"
    return {
        REPORT: TEXT.format(**numbers),
        CHART: chart(results, numbers["ttl"]),
        README: readme,
    }


def _old(root: Path, name: str) -> str:
    file = root / name
    return file.read_text() if file.is_file() else ""


def differences(files: dict[str, str], root: Path) -> list[str]:
    """Which of them say something else now, or are not there."""
    return [name for name, text in files.items() if _old(root, name) != text]
