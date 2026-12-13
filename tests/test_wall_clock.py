"""A note's `Wall clock:` line is the tool's, never typed (D1-59, 10 recurrences). Print it with
`uv run python scripts/ledger.py --wall-clock <base>`.

Retro 1b-v-1: typed by hand, it said 13:30 for a last commit at 13:23 → the line from git. Retro
1b-v-2: git's span (first → last commit) left out plan mode before the first commit and the push,
CI and merge after the note, and the check ignored text after the `)`, where "~6 h" was typed for a
2.5 h part. The session is not in git: its start comes from the Claude Code transcripts, its end
from the branch's merge (or last commit), and from 1b-v-2 on the whole line is checked."""
import re
import subprocess
from datetime import datetime
from pathlib import Path

import pytest

from scripts.ledger import note_parts, part_commits, session_start, transcript_points, wall_clock

ROOT = Path(__file__).resolve().parents[1]
SINCE = "2026-12-09"   # Part 6c-fixes-1b-v-1, the first part whose line is checked against git
# before 1b-v-2: git's first → last commit, prose allowed after it (frozen: those notes are history)
OLD = re.compile(r"^Wall clock: (\d+\.\d) h \(first commit (\S+ \S+) → last commit (\S+ \S+)\)", re.M)
# from 1b-v-2 (a part whose heading names its branch): the tool's whole line, nothing after it
NEW = re.compile(r"Wall clock: (\d+\.\d) h \(session start (\S+ \S+) → (last commit|merge) (\S+ \S+)\)")
BRANCH = re.compile(r"`([\w./-]+)`")


def _at(s: str) -> datetime:
    return datetime.fromisoformat(s)


def test_the_line_runs_from_the_session_start_to_the_merge_in_the_commits_zone():
    start, end = _at("2026-12-12T22:05:42+00:00"), _at("2026-12-12T19:35:40-05:00")
    assert wall_clock(start, end, "merge") == (
        "Wall clock: 2.5 h (session start 2026-12-12 17:05 → merge 2026-12-12 19:35)")
    # hours are the span of the minutes printed, so the line checks against itself
    assert wall_clock(_at("2026-12-09T12:00:59-05:00"), _at("2026-12-09T12:03:00-05:00"),
                      "last commit").startswith("Wall clock: 0.1 h (session start 2026-12-09 12:00")


def _points(*rows: tuple[str, str | None]) -> list[tuple[datetime, str | None]]:
    return [(_at(t), b) for t, b in rows]


FLOOR = _at("2026-12-12T14:12:39-05:00")   # PR #50's merge: 1b-v-2's base


def test_the_session_starts_where_the_work_did_not_at_the_first_commit():
    # 1b-v-2 as its transcripts have it: 1b-v-m's close on main after #50, 2.5 h idle, then the
    # brief at 17:05 in the old session, /clear, plan mode, the branch at 17:30
    real = _points(("2026-12-12T14:12:43-05:00", "main"), ("2026-12-12T14:35:35-05:00", "main"),
                   ("2026-12-12T17:05:42-05:00", "main"), ("2026-12-12T17:07:35-05:00", None),
                   ("2026-12-12T17:21:00-05:00", "main"), ("2026-12-12T17:30:42-05:00", "5.8c-1b-v-2"),
                   ("2026-12-12T19:30:00-05:00", "5.8c-1b-v-2"))
    assert session_start(real, "5.8c-1b-v-2", FLOOR) == _at("2026-12-12T17:05:42-05:00")
    # no idle gap: the run goes back to the base's merge, never past it
    busy = _points(("2026-12-12T14:00:00-05:00", "main"), ("2026-12-12T14:30:00-05:00", "main"),
                   ("2026-12-12T15:00:00-05:00", "5.8c-1b-v-2"))
    assert session_start(busy, "5.8c-1b-v-2", FLOOR) == _at("2026-12-12T14:30:00-05:00")
    # another branch's work before it is that part's, not this one's
    other = _points(("2026-12-12T15:00:00-05:00", "5.8c-x"), ("2026-12-12T15:10:00-05:00", "main"),
                    ("2026-12-12T15:20:00-05:00", "5.8c-1b-v-2"))
    assert session_start(other, "5.8c-1b-v-2", FLOOR) == _at("2026-12-12T15:10:00-05:00")
    # an 89-minute pause (waiting on a review) is the same session; 90 ends it
    pause = _points(("2026-12-12T15:00:00-05:00", "main"), ("2026-12-12T16:29:00-05:00", "main"),
                    ("2026-12-12T17:59:00-05:00", "5.8c-1b-v-2"))
    assert session_start(pause, "5.8c-1b-v-2", FLOOR) == _at("2026-12-12T17:59:00-05:00")
    assert session_start(pause[:2] + [(_at("2026-12-12T17:58:00-05:00"), "5.8c-1b-v-2")], "5.8c-1b-v-2",
                         FLOOR) == _at("2026-12-12T15:00:00-05:00")
    # UTC transcript times and a local floor compare as instants
    utc = [(_at("2026-12-12T22:05:42+00:00"), "main"), (_at("2026-12-12T22:30:42+00:00"), "5.8c-1b-v-2")]
    assert session_start(utc, "5.8c-1b-v-2", FLOOR) == _at("2026-12-12T17:05:42-05:00")
    assert session_start(real, "5.8c-never", FLOOR) is None


def _parts():
    """(heading, branch or None, section) of every `## Part` dated from SINCE."""
    out = []
    for note in sorted((ROOT / "docs" / "baselines").glob("phase5_8*.md")):
        for sec in note_parts(note.read_text()):
            head = sec.splitlines()[0]
            day = re.search(r"\d{4}-\d{2}-\d{2}", head)
            if day and day.group() >= SINCE:
                out.append((head, (b.group(1) if (b := BRANCH.search(head)) else None), sec))
    return out


def test_every_parts_wall_clock_is_the_tools_line_and_true():
    """Each `## Part` from 1b-v-1 on has the line (none is skipped). A part naming its branch: the
    whole line is the tool's form, its end is a commit or the merge of that branch, and where this
    machine keeps the transcripts its start is recomputed (the newest part's must be there)."""
    log = subprocess.run(["git", "-C", str(ROOT), "log", "--all", "--format=%ci"], capture_output=True, text=True)
    if log.returncode:   # mutmut's copy is no repo: the pure tests above are its check there
        pytest.skip("not a git checkout")
    minutes = {t[:16] for t in log.stdout.split("\n") if t}
    parts = _parts()
    bound = [p for p in parts if p[1]]
    assert len(parts) >= 5 and bound, "no vacuous pass: 1b-v-1 to 1b-v-2 are bound"
    keeps = (Path.home() / ".claude" / "projects").is_dir()
    for head, branch, sec in parts:
        if not branch:
            m = OLD.search(sec)
            assert m, f"{head}: no wall clock line"
            hours, first, last = m.groups()
            assert {first, last} <= minutes, (head, first, last)
        else:
            line = next((ln for ln in sec.splitlines() if ln.startswith("Wall clock:")), "")
            m = NEW.fullmatch(line)
            assert m, f"{head}: {line!r} is not the tool's whole line"
            hours, first, _, last = m.groups()
            got = part_commits(branch)
            assert got, f"{head}: no commits of {branch}"
            ends = {f"{t:%Y-%m-%d %H:%M}" for t in got["times"] + ([got["merge"]] if got["merge"] else [])}
            assert last in ends, (head, last)
            if keeps and (pts := transcript_points(got["floor"])):
                start = session_start(pts, branch, got["floor"])
                if start or (head, branch, sec) == bound[-1]:
                    zone = got["times"][0].tzinfo   # the tool prints in the commits' zone
                    assert start and f"{start.astimezone(zone):%Y-%m-%d %H:%M}" == first, (head, start, first)
        span = (_at(last) - _at(first)).total_seconds() / 3600
        assert hours == f"{span:.1f}", head


def test_a_line_with_words_after_it_is_not_the_tools():
    line = "Wall clock: 2.5 h (session start 2026-12-12 17:05 → merge 2026-12-12 19:35)"
    assert NEW.fullmatch(line)
    assert not NEW.fullmatch(line + ", plus ~6 h of plan mode")
    assert not NEW.fullmatch(line.replace("session start", "first commit"))
