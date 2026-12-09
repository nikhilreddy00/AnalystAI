"""A note's `Wall clock:` line is git's, not typed (retro 1b-v-1, D1-59: it said 13:30 for a last
commit at 13:23). Print it with `uv run python scripts/ledger.py --wall-clock <base>`."""
import re
import subprocess
from datetime import datetime
from pathlib import Path

import pytest

from scripts.ledger import wall_clock

ROOT = Path(__file__).resolve().parents[1]
SINCE = "2026-12-09"   # Part 6c-fixes-1b-v-1, the first part whose line is checked against git
LINE = re.compile(r"^Wall clock: (\d+\.\d) h \(first commit (\S+ \S+) → last commit (\S+ \S+)\)", re.M)


def test_the_line_is_the_span_of_its_commits():
    assert wall_clock(["2026-12-09T13:23:48-05:00", "2026-12-09T12:24:28-05:00", "2026-12-09T12:42:17-05:00"]) == (
        "Wall clock: 1.0 h (first commit 2026-12-09 12:24 → last commit 2026-12-09 13:23)")
    assert wall_clock(["2026-12-08T20:40:00-05:00", "2026-12-09T01:34:00-05:00"]) == (
        "Wall clock: 4.9 h (first commit 2026-12-08 20:40 → last commit 2026-12-09 01:34)")
    # 3 minutes is 0.05 h exactly, on the rounding edge: an hour of 3,601 s would say 0.0
    assert wall_clock(["2026-12-09T12:00:00-05:00", "2026-12-09T12:03:00-05:00"]).startswith("Wall clock: 0.1 h")


def test_each_new_parts_wall_clock_names_real_commits():
    """Every `## Part` section dated from 1b-v-1 on: both minutes are commit times in git, and the
    hours are their span."""
    log = subprocess.run(["git", "-C", str(ROOT), "log", "--all", "--format=%ci"], capture_output=True, text=True)
    if log.returncode:   # mutmut's copy is no repo: the pure test above is its check there
        pytest.skip("not a git checkout")
    minutes = {t[:16] for t in log.stdout.split("\n") if t}
    checked = 0
    for note in sorted((ROOT / "docs" / "baselines").glob("phase5_8*.md")):
        for sec in re.split(r"(?m)^(?=## Part )", note.read_text())[1:]:
            day = re.search(r"\d{4}-\d{2}-\d{2}", sec.splitlines()[0])
            if not day or day.group() < SINCE or not (m := LINE.search(sec)):
                continue
            hours, first, last = m.groups()
            assert {first, last} <= minutes, (sec.splitlines()[0], first, last)
            span = (datetime.fromisoformat(last) - datetime.fromisoformat(first)).total_seconds() / 3600
            assert hours == f"{span:.1f}", sec.splitlines()[0]
            checked += 1
    assert checked >= 1   # no vacuous pass: 1b-v-1's note is bound
