"""What the checks from Phase 7 on ask of their labs (Sections 4.5, 7.6 and 8.1)."""

from __future__ import annotations

import atexit
import re
from collections.abc import Callable, Sequence
from functools import cache, cached_property

from abr import ROOT, RUNS
from abr.checks.common import Verdict
from abr.config import load
from abr.lab import gen
from abr.lab.backend import NOC, Backend, LocalBackend
from abr.lab.clab import renew
from abr.lab.scenarios import FILE, Record, Runner, Scenarios, verdict


@cache
def local_lab() -> LocalBackend:
    """The local lab from the start, stopped when this program ends. Its keys last a day."""
    LocalBackend(gen.FILE, gen.RUN).down()
    try:
        gen.check(gen.FILE, gen.RUN)
    except ValueError:
        renew(gen.FILE, gen.RUN)
    lab = LocalBackend(gen.FILE, gen.RUN)
    atexit.register(lab.down)
    return lab


class LabChecks:
    def __init__(
        self, lab: Callable[[], Backend], limit: float = 0, scenarios: Sequence[str] = ()
    ) -> None:
        """`limit` is for starting the lab from nothing, in seconds."""
        self._lab, self._limit, self._scenarios = lab, limit, scenarios
        self.runs: list[Record] = []  # all records, also of runs that do not count

    @cached_property
    def _runner(self) -> Runner:
        return Runner(self._lab(), RUNS)

    def up(self) -> tuple[bool, str]:
        lab = self._lab()
        lab.stop()
        seconds = lab.up()
        states = [
            one["state"]
            for domain in lab.gateways
            for one in lab.admin(domain, "GET", "/summary")["neighbors"]
        ]
        done = states.count("established")
        return done == len(states) == 12 and seconds < self._limit, (
            f"{done} of {len(states)} session ends established after {seconds:.1f} s "
            f"(limit {self._limit:.0f})"
        )

    def routes(self) -> tuple[bool, str]:
        """Compared with the table in the spec, not with what the code expects."""
        spec = (ROOT / "PROJECT_SPEC.md").read_text()
        section = spec.partition("\n### 4.5 ")[2].partition("\n### ")[0]
        row = r"^\| `(\S+/\S+)` \| (yes|no) \| [^|]+ \| ([a-z ]+) \| (\d+) \|"
        table = {
            (name, safe == "yes", path, int(preference))
            for name, safe, path, preference in re.findall(row, section, re.M)
        }
        best = {
            (
                one["capability"],
                one["safe"],
                " ".join(domain.removesuffix(".example") for domain in one["path"][::-1]),
                one["preference"],
            )
            for one in self._lab().admin(NOC, "GET", "/routes")["routes"]
            if one["best"]
        }
        if wrong := best ^ table:
            return False, f"only in the lab or only in Section 4.5: {sorted(wrong)}"
        return len(table) == 4, f"gw-noc has exactly the {len(table)} routes of Section 4.5"

    def record(self, name: str) -> Record:
        """One run with the limits of Section 8.1, or more if the first ones do not count."""
        [(_, one, lateness)] = load(FILE, Scenarios).choose([name], None)
        for record in self._runner.run(name, one, lateness, 1):
            self.runs.append(record)
        return record

    def scenario(self, name: str) -> Verdict:
        return lambda: verdict(self.record(name))

    def twice(self) -> tuple[bool, str]:
        if missing := set(self._scenarios) - {one["scenario"] for one in self.runs}:
            return False, f"{', '.join(sorted(missing))} did not run"
        unsafe = [one for one in self.runs if not one["parameters"]["safe"]]
        count = sum(one["metrics"]["twice"] for one in unsafe)
        return count == 0, f"{count} change requests executed twice in all runs"
