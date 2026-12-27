"""The report (Section 7.6): which runs count, and that all its numbers come out of them."""

import json
import math
import re
import shutil
import subprocess
from xml.etree import ElementTree

import pytest
from typer.testing import CliRunner

from abr import jsonl
from abr.cli import app
from abr.config import load
from abr.lab import report
from abr.lab.report import CHART, GROUPS, README, REPORT, build, collect, period, spread
from abr.lab.scenarios import FILE, Scenarios, measure

CHOSEN = {name: one for group in GROUPS for name, one, _ in load(FILE, Scenarios).choose([], group)}
NOW = "1111111" + "c" * 33  # the commit with the code of now
MACHINE = {
    "cpu": "A Processor @ 3.60GHz",
    "cpus": 8,
    "memory_gib": 11.7,
    "kernel": "6.1.2-test",
    "python": "3.14.11",
    "docker": "29.1.2",
    "containerlab": "0.8.3",
}


MINE = """\
# Title

<!-- headline, written by make report -->
old
<!-- end of headline -->

Mine.

<!-- results, written by make report -->
<!-- end of results -->

Also mine.
"""


@pytest.fixture
def place(tmp_path, monkeypatch):
    """A README, and five runs of every scenario that are just good enough."""
    monkeypatch.setattr(report, "same_code", lambda commit: commit == NOW)
    (tmp_path / README).write_text(MINE)
    for name in CHOSEN:
        for number in range(1, 6):
            run(tmp_path, name, number)
    return tmp_path


def run(place, name, number, *, metrics=None, failed=(), **more):
    """One run as the runner writes it down. `failed`: when, in seconds after the fault."""
    one = CHOSEN[name]
    asked = min(round(one.rate * one.seconds), one.at_most.get("requests", math.inf))
    found = measure("", 0, 0, [], [], []) | {"requests": asked}
    limits = {key: value for key, value in one.at_most.items() if value}
    for key, value in (limits | one.at_least).items():
        first, dot, part = key.partition(".")
        if dot:
            found[first] |= {part: value}
        elif found[first] is None or key in one.at_least:
            found[first] = value
    parameters = one.model_dump(mode="json", exclude={"path", "at_most", "at_least", "show"})
    folder = (
        place / "runs" / f"20261224T{list(CHOSEN).index(name):02}{number:02}00.000Z-clab-{name}"
    )
    record = {
        "run": folder.name,
        "scenario": name,
        "parameters": parameters,
        "commit": NOW,
        "machine": MACHINE,
        "t0": 1000.0,
        "healed": 1060.0,
        "metrics": found | {"path": one.path} | (metrics or {}),
        "path": one.path,
        "at_most": one.at_most,
        "at_least": one.at_least,
        "show": one.show,
        "problems": [],
    }
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "run.json").write_text(json.dumps(record | more))
    jsonl.write(folder / "requests.jsonl", [{"sent": 999.0, "error": None}])
    jsonl.write(folder / "requests.jsonl", [{"sent": 1000 + t, "error": "X"} for t in failed])
    return folder


def files(place, *span):
    return build(collect(place / "runs", *span), place)


def row(text, name):
    [line] = [line for line in text.splitlines() if line.startswith(f"| {name} |")]
    return line


# Numbers


@pytest.mark.parametrize(
    ("values", "text"),
    [
        ([3, 1, 2], "2 (1 to 3)"),
        ([0, 0, 0], "0"),
        ([0, 0, 0, 1000], "0 (0 to 1,000)"),
        ([1, 2], "1.5 (1 to 2)"),
        ([None, None], "never"),
        ([5, None, 7], "7 (5 to never)"),
    ],
)
def test_the_median_and_how_far_the_others_are(values, text):
    assert spread([{"metrics": {"failed": one}} for one in values], "failed") == text


def test_a_time():
    runs = [{"metrics": {"reroute": one}} for one in (0.204, 0.1, 1.23456)]
    assert spread(runs, "reroute", "{:.2f}", " s") == "0.20 s (0.10 to 1.23)"
    assert spread(runs[:1] * 2, "reroute", "{:.0f}", " ms", 1000) == "204 ms"
    close = [{"metrics": {"reroute": one}} for one in (0.201, 0.202)]
    assert spread(close, "reroute", "{:.2f}", " s") == "0.20 s"  # nobody can see a difference


def test_the_tables(place):
    for number, (failed, reroute) in enumerate(
        [(0, 0.1), (2, 0.3), (0, 0.15), (1, 0.25), (0, 0.2)], 1
    ):
        run(place, "F1", number, metrics={"failed": failed, "reroute": reroute, "unknown": failed})
    run(place, "F4", 3, metrics={"reroute": 3.5})
    run(place, "F5", 2, metrics={"path": "west"})
    run(place, "F5", 4, metrics={"path": None})
    for number in range(1, 6):
        run(place, "D3-no-limit", number, metrics={"delay": 26.64, "late": 3})
        run(place, "B1", number, metrics={"failed": 838, "reroute": None})
        run(place, "N1", number, metrics={"slower": 0.0198})
        run(place, "D2", number, metrics={"unknown": 10, "settled": 10})
        run(
            place,
            "C1",
            number,
            metrics={"learned": 1000, "converged": 1.914, "memory": 56, "cpu": 3.7},
        )
        run(place, "C2-two", number, metrics={"median": 6.4, "p99": 7.83})
    text = files(place)[REPORT]
    assert row(text, "F1") == (
        "| F1 | Agent killed | 0 (0 to 2) of 240 | 0 (0 to 2) | 0.20 s (0.10 to 0.30) | hub west"
        " | 2 failed, 0.5 s | 5 of 5 |"
    )
    assert row(text, "F4").endswith("| 3.00 s (3.00 to 3.50) | hub west | 3 s | 4 of 5 |")
    assert row(text, "F5").endswith("| hub east or none or west | 5 failed, 3 s | 3 of 5 |")
    assert row(text, "N1").endswith(
        "| 0 of 1,260 | 0 | 20 ms | 0 failed, 0 lost, 0.06 s longer | 5 of 5 |"
    )
    assert row(text, "N3").endswith("| none | 5 of 5 |")
    assert (
        row(text, "F2-idle") == "| F2-idle | Agent frozen, no requests | 4.50 s | 4.5 s | 5 of 5 |"
    )
    assert row(text, "B1").endswith("| 838 of 900 | never | 0 answered again | 5 of 5 |")
    assert row(text, "H0") == "| H0 | No attack | 0 | 0 | 0 | 0 | nothing |"
    assert row(text, "H1") == (
        "| H1 | More specific name, own grant | 100 | 0 | 0 | 0 | `grant_unknown_key` |"
    )
    assert row(text, "H2b") == (
        "| H2b | Real path without the hop of hub | - | 100 | - | 0 | `bad_hop_signature` |"
    )
    assert row(text, "H3").endswith("| 100 | 100 | 100 | 0 | `route_leak` |")
    assert row(text, "H5").endswith(
        "| 0. If hub chooses again as an IP router does, 100 | 10 of 10 |"
    )
    assert row(text, "H7").endswith("| 0, `CARD_DIGEST_MISMATCH` | 5 of 5 |")
    assert row(text, "D1-naive").endswith("| 0 | 0 | 1 | 0 | 0 | 5 of 5 |")
    assert row(text, "D2").endswith("| 10 | 10 | 0 | 0 | 0 | 5 of 5 |")
    assert "The last one began 26.6 s after it was sent" in text
    assert (
        row(text, "C1")
        == "| C1 | 1.91 s | 0 | 56 MiB | 3.7 percent of a core | 30 s, 0 lost, 0 failed | 5 of 5 |"
    )
    assert row(text, "C2-two").endswith("| 6.4 ms | 7.8 ms | 5 of 5 |")
    assert (
        row(text, "Computer") == "| Computer | A Processor @ 3.60GHz, 8 CPUs, 11.7 GiB of memory |"
    )
    assert row(text, "Commit") == "| Commit | `1111111` |"
    assert (
        row(text, "Runs that count")
        == f"| Runs that count | {len(CHOSEN) * 5} of {len(CHOSEN) * 5} |"
    )


# Which runs count


def counted(place, name):
    return [one["run"] for one in collect(place / "runs").runs[name]]


def test_all_runs_count_also_those_that_missed_a_limit(place):
    extra = run(place, "F1", 6, metrics={"failed": 7})
    assert len(counted(place, "F1")) == 6
    assert extra.name in counted(place, "F1")


@pytest.mark.parametrize(
    "more",
    [
        {"commit": "2222222" + "c" * 33},  # other code
        {"commit": None},
        {"at_most": {"failed": 3}},  # another limit than now
        {"show": ["unknown"]},
        {"path": "west"},
        {"parameters": {"seconds": 60}},
        {"scenario": "gone"},
    ],
)
def test_a_run_of_something_else_does_not_count(place, more):
    if "parameters" in more:
        now = json.loads((run(place, "F1", 6) / "run.json").read_text())["parameters"]
        more = {"parameters": now | more["parameters"]}
    run(place, "F1", 6, **more)
    assert len(counted(place, "F1")) == 5
    assert "commit" not in more or not collect(place / "runs").left_out


def test_a_better_title_makes_no_run_old(place):
    folder = run(place, "F1", 1)
    record = json.loads((folder / "run.json").read_text())
    run(place, "F1", 1, parameters=record["parameters"] | {"title": "Agent killed at noon"})
    assert len(counted(place, "F1")) == 5


def test_a_run_where_something_went_wrong_is_named(place):
    run(place, "F1", 6, problems=["the lab did not come back"])
    text = files(place)[REPORT]
    assert "\n- F1: the lab did not come back\n" in text
    assert row(text, "F1").endswith("| 5 of 5 |")
    total = len(CHOSEN) * 5
    assert row(text, "Runs that count") == f"| Runs that count | {total} of {total + 1} |"
    names = sorted(one.name for one in (place / "runs").iterdir())
    assert (
        row(text, "First and last run") == f"| First and last run | `{names[0]}`, `{names[-1]}` |"
    )


def test_changes_that_ran_twice_or_late_are_counted_in_all_other_runs(place):
    run(place, "F3", 2, metrics={"twice": 1})
    run(place, "H4", 1, metrics={"late": 2})
    run(place, "F7", 1, metrics={"twice": 10, "late": 0})  # may be done twice
    run(place, "D1-naive", 1, metrics={"twice": 10})
    run(place, "D3-no-limit", 1, metrics={"late": 10})
    unsafe = 5 * (len(CHOSEN) - 3)
    text = files(place)[REPORT]
    assert f"In the other {unsafe} runs with changes, 1 ran twice and 2 began too late." in text


def test_runs_without_containers_do_not_count(place):
    folder = run(place, "F1", 6)
    folder.rename(folder.with_name(folder.name.replace("-clab-", "-local-")))
    assert len(counted(place, "F1")) == 5


def test_too_few_runs_make_no_report(place):
    for name, number in (("F1", 5), ("C1", 4), ("C1", 5)):
        run(place, name, number, commit=None)
    with pytest.raises(ValueError, match="F1 4, C1 3\nmake scenarios BACKEND=clab N=5") as error:
        files(place)
    assert "F2" not in str(error.value)


# The files


def test_no_name_is_left_in_the_texts(place):
    for text in files(place).values():
        assert not re.search(r"\{\w*[}:]|\{\w+\.", text)  # the braces of CSS have spaces inside
        assert "None" not in text and "nan" not in text and "inf" not in text


def test_only_the_two_parts_change_in_the_readme(place):
    text = files(place)[README]
    parts = re.split(r"(<!-- .*? -->\n)", text)
    assert [parts[0], parts[4], parts[8]] == ["# Title\n\n", "\nMine.\n\n", "\nAlso mine.\n"]
    assert parts[1::2] == re.findall(r"<!-- .*? -->\n", MINE)
    assert parts[2].startswith("\n- The agent of a partner dies: 0 of 240 requests fail")
    assert parts[2].endswith(f"\n\n![Failed requests over time]({CHART})\n\n")
    assert "old" not in parts[2]
    (place / README).write_text(text)
    assert files(place)[README] == text


@pytest.mark.parametrize("line", [2, 4, 8, 9])
def test_a_readme_without_a_place_for_the_results(place, line):
    lines = MINE.splitlines(keepends=True)
    del lines[line]
    (place / README).write_text("".join(lines))
    with pytest.raises(ValueError, match="README.md has no place for the (headline|results): <!--"):
        files(place)


def test_the_tables_in_the_readme_are_those_of_the_report(place):
    text = files(place)
    lines = [line for line in text[README].splitlines() if line.startswith("| ")]
    assert set(lines) < set(text[REPORT].splitlines())
    names = {line.split(" | ")[0][2:] for line in lines}
    assert {"F1", "F8", "N2", "B0", "B1", "B2", "H0", "H3b", "D1-naive", "D3", "C1"} <= names
    assert (
        "(A Processor @ 3.60GHz, 8 CPUs, 11.7 GiB, Linux 6.1.2-test, Python 3.14.11, "
        in text[README]
    )


def test_the_headline(place):
    for number in range(1, 6):
        run(place, "F1", number, metrics={"failed": number % 2, "reroute": 0.1 * number})
        run(place, "H1-off", number, metrics={"by": {"agent-rogue": 100}})
        run(place, "D1-naive", number, metrics={"twice": 10})
    text = files(place)[README]
    for words in (
        "- The agent of a partner dies: 1 (0 to 1) of 240 requests fail, and after 0.30 s"
        " (0.10 to 0.50) another company answers.\n",
        " without checks they get 100 of 100 requests, and with signed grants 0.\n",
        ": 10 of them run twice if everything is sent again, and 0 with ABRP.\n",
    ):
        assert words in text


# The report that is there, checked again


def written(place):
    for name, text in files(place).items():
        (place / name).parent.mkdir(parents=True, exist_ok=True)
        (place / name).write_text(text)


@pytest.mark.parametrize("day", [23, 25])
def test_another_run_does_not_make_the_report_wrong(place, day):
    written(place)
    later = place / f"runs/202612{day}T000000.000Z-clab-F1"
    shutil.copytree(run(place, "F1", 5), later)
    record = json.loads((later / "run.json").read_text())
    record |= {"run": later.name, "metrics": record["metrics"] | {"failed": 99}}
    (later / "run.json").write_text(json.dumps(record))
    again = files(place, *period(place))
    assert report.differences(again, place) == []
    assert "99" in files(place)[REPORT]


def test_a_number_somebody_typed_is_found(place):
    written(place)
    old = (place / REPORT).read_text()
    (place / REPORT).write_text(old.replace("| 5 of 5 |", "| 6 of 5 |", 1))
    (place / CHART).unlink()
    assert report.differences(files(place, *period(place)), place) == [REPORT, CHART]


def test_no_report_to_check(place):
    with pytest.raises(ValueError, match="REPORT.md does not name its runs, run make report"):
        files(place, *period(place))


# The chart


def test_the_chart(place):
    for number in range(1, 6):
        run(place, "B1", number, metrics={"failed": 838}, failed=[n / 20 for n in range(838)])
        run(place, "B2", number, metrics={"failed": 4 * number}, failed=[1.2] * 4 * number)
    picture = ElementTree.fromstring(files(place)[CHART])  # noqa: S314, our own file
    tag = "{http://www.w3.org/2000/svg}"
    said = [one.text for one in picture.iter(f"{tag}text")]
    assert {"ABRP", "Fixed partner", "Directory entry, kept for 30 s"} <= set(said)
    numbers = [int(one) for one in said if one.isdecimal()]
    assert numbers == [0, 200, 400, 600, 800, 0, 10, 20, 30, 40]
    assert "12 (4 to 20) of 900 failed" in said
    lines = [
        [tuple(map(float, point.split(","))) for point in one.get("points").split()]
        for one in picture.iter(f"{tag}polyline")
    ]
    assert len(lines) == 3 and {len(line) for line in lines} == {91}
    for line in lines:
        assert line[0] == (56, 320) and line[-1][0] == 556  # nothing has failed yet at the start
        assert [x for x, _ in line] == sorted(x for x, _ in line)
        assert [y for _, y in line] == sorted((y for _, y in line), reverse=True)
    abrp, fixed, directory = lines
    assert {y for _, y in abrp} == {320}
    assert fixed[-1][1] == 76  # 838 is the most, so it is at the top
    assert directory[-1][1] == pytest.approx(320 - 12 / 838 * 244, abs=0.1)
    # 1.2 s after the fault is between the points for 1.0 and 1.5 s
    assert [y for _, y in directory][:9] == [320] * 9 and directory[9][1] < 320


def test_the_chart_has_another_color_for_everything_but_the_lines_in_the_dark_theme(place):
    run(place, "B1", 1, metrics={"failed": 838}, failed=[1.2] * 838)
    light, dark = files(place)[CHART].split("@media (prefers-color-scheme: dark)")
    rules, drawn = dark.split("</style>")
    colors = set(re.findall(r'="(#[0-9a-f]{6})"', light + drawn))
    lines = set(re.findall(r'<polyline [^>]*stroke="(#[0-9a-f]{6})"', drawn))
    assert colors - lines == set(re.findall(r'="(#[0-9a-f]{6})"', rules))


def test_the_worst_run_fits_into_the_chart(place):
    run(place, "B1", 1, metrics={"failed": 100}, failed=[1] * 100)
    picture = ElementTree.fromstring(files(place)[CHART])  # noqa: S314, our own file
    [_, band, _] = picture.iter("{http://www.w3.org/2000/svg}polygon")
    assert min(float(one.split(",")[1]) for one in band.get("points").split()) == 76


def test_a_chart_without_any_failure(place):
    for name in ("B0", "B1", "B2"):
        for number in range(1, 6):
            run(place, name, number, metrics={"failed": 0})
    ElementTree.fromstring(files(place)[CHART])  # noqa: S314, our own file


# Whether the code is still the same


@pytest.fixture
def repo(tmp_path):
    def git(*argv):
        name = ["-c", "user.name=T", "-c", "user.email=t@t.example"]
        done = subprocess.run(["git", *name, *argv], cwd=tmp_path, capture_output=True, text=True)
        assert done.returncode == 0, done.stderr
        return done.stdout.strip()

    for name in ("src/abr/gateway.py", "src/abr/cli.py", "lab/lab.yaml", "lab/scenarios.yaml"):
        file = tmp_path / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("1\n")
    git("init", "-q")
    git("add", ".")
    git("commit", "-qm", "one")
    return tmp_path, git("rev-parse", "HEAD")


@pytest.mark.parametrize(
    ("name", "same"),
    [
        ("src/abr/gateway.py", False),
        ("lab/lab.yaml", False),
        ("uv.lock", False),
        ("src/abr/new.py", False),
        ("src/abr/cli.py", True),
        ("lab/scenarios.yaml", True),
        ("lab/catalog.yaml", True),
        ("README.md", True),
    ],
)
def test_what_makes_a_run_old(repo, name, same):
    root, commit = repo
    assert report.same_code(commit, root)
    (root / name).write_text("2\n")
    subprocess.run(["git", "add", "."], cwd=root, check=True)
    assert report.same_code(commit, root) is same


def test_a_commit_that_says_nothing(repo):
    root, commit = repo
    for other in (None, "", f"{commit}-dirty", "0" * 40):
        assert not report.same_code(other, root)


# The command


@pytest.fixture
def lab_report(place, monkeypatch):
    monkeypatch.setattr("abr.ROOT", place)
    monkeypatch.setattr("abr.RUNS", place / "runs")
    return lambda *more: CliRunner().invoke(app, ["lab", "report", *more])


def test_the_command(place, lab_report):
    done = lab_report()
    assert (done.exit_code, done.output) == (0, f"{REPORT}\n{CHART}\n{README}\n")
    done = lab_report()
    assert (done.exit_code, done.output) == (0, "")  # there was nothing to do
    assert lab_report("--check").exit_code == 0
    (place / CHART).write_text("")
    done = lab_report("--check")
    assert done.exit_code == 1
    assert "docs/img/baselines.svg: not what the runs say, run make report" in done.output
    assert (place / CHART).read_text() == ""
