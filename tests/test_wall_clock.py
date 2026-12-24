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

from scripts.ledger import (BASE, merged_branches, note_parts, part_commits, session_start,
                            transcript_points, wall_clock)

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
    # hours are the span of the minutes printed, so the line checks against itself: 3 min prints
    # 0.1 (0.05 h), a hair under it 0.0, 9 min 0.1 (0.15 h), a hair over it 0.2
    assert wall_clock(_at("2026-12-09T12:00:59-05:00"), _at("2026-12-09T12:03:00-05:00"),
                      "last commit").startswith("Wall clock: 0.1 h (session start 2026-12-09 12:00")
    assert wall_clock(_at("2026-12-09T12:00:00.000001-05:00"), _at("2026-12-09T12:03:00-05:00"),
                      "merge").startswith("Wall clock: 0.1 h")
    for end in ("12:09:00.000001", "12:09:01", "12:09:30.5"):
        assert wall_clock(_at("2026-12-09T12:00:00-05:00"), _at(f"2026-12-09T{end}-05:00"),
                          "merge").startswith("Wall clock: 0.1 h (session start 2026-12-09 12:00 → merge 2026-12-09 12:09)")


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
    # the floor itself is in: a line at the merge's second, before or on the branch
    at = [(FLOOR, "main"), (FLOOR + (_at("2026-12-12T15:00:00-05:00") - FLOOR), "5.8c-1b-v-2")]
    assert session_start(at, "5.8c-1b-v-2", FLOOR) == FLOOR
    assert session_start([(FLOOR, "5.8c-1b-v-2")], "5.8c-1b-v-2", FLOOR) == FLOOR


def _parts():
    """(heading, branch or None, section) of every `## Part` dated from SINCE or naming its branch
    (a missing or mistyped date never takes a Part out)."""
    out = []
    for note in sorted((ROOT / "docs" / "baselines").glob("phase5_8*.md")):
        for sec in note_parts(note.read_text()):
            head = sec.splitlines()[0]
            day = re.search(r"\d{4}-\d{2}-\d{2}", head)
            branch = b.group(1) if (b := BRANCH.search(head)) else None
            if branch or (day and day.group() >= SINCE):
                out.append((head, branch, sec))
    return out


def _tool_line(branch: str, base: str = BASE, root: Path = ROOT, home=None) -> str:
    """What to paste instead of a wrong line: the tool's, or its refusal (retro 1b-3d-2)."""
    from scripts.ledger import clock_line
    try:
        return f"the tool's line: {clock_line(base, branch, root, home)}"
    except SystemExit as e:
        return f"the tool says: {e}"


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
            assert m, f"{head}: {line!r} is not the tool's whole line; {_tool_line(branch)}"
            hours, first, _, last = m.groups()
            got = part_commits(branch, BASE)
            assert got, f"{head}: no commits of {branch}"
            ends = {f"{t:%Y-%m-%d %H:%M}" for t in got["times"] + ([got["merge"]] if got["merge"] else [])}
            assert last in ends, (head, last, _tool_line(branch))
            pts = transcript_points(got["reach"]) if keeps else None
            # on a machine with transcripts (this Mac, the pre-push hook), this repo's must be found,
            # from a worktree too (the full suite runs in one)
            assert pts is not None or not keeps or (head, branch, sec) != bound[-1], "no transcripts for this repo"
            if pts:
                start = session_start(pts, branch, got["floor"], got["reach"])
                if start or (head, branch, sec) == bound[-1]:
                    zone = got["times"][0].tzinfo   # the tool prints in the commits' zone
                    assert start and f"{start.astimezone(zone):%Y-%m-%d %H:%M}" == first, (
                        head, start, first, _tool_line(branch))
        span = (_at(last) - _at(first)).total_seconds() / 3600
        assert hours == f"{span:.1f}", head


def _repo(tmp_path):
    """A scratch repo: main c0 (01:00), 5.8c-a (02:00, 03:00) merged by GitHub's subject (04:00),
    5.8c-b (06:00) merged by a local subject (07:00), 5.8c-c (08:00) checked out, unmerged."""
    import os
    root = tmp_path / "repo"
    root.mkdir()

    def git(*a, at=None):
        env = {**os.environ, **({"GIT_COMMITTER_DATE": at, "GIT_AUTHOR_DATE": at} if at else {})}
        return subprocess.run(["git", "-C", str(root), *a], check=True, capture_output=True, text=True,
                              env=env).stdout

    def commit(name, at):
        (root / name).write_text(name)
        git("add", name)
        git("commit", "-qm", name, at=at)
    git("init", "-q", "-b", "trunk")   # never `main`: a ledger.py that types it fails (D1-59)
    git("config", "user.email", "t@t")
    git("config", "user.name", "t")
    commit("c0", "2026-12-12T01:00:00-05:00")
    git("switch", "-qc", "5.8c-a")
    commit("a1", "2026-12-12T02:00:00-05:00")
    commit("a2", "2026-12-12T03:00:00-05:00")
    git("switch", "-q", "trunk")
    git("merge", "-q", "--no-ff", "-m", "Merge pull request #7 from me/5.8c-a", "5.8c-a", at="2026-12-12T04:00:00-05:00")
    commit("Merge 5.8c-fake: a plain commit with a merge's subject", "2026-12-12T05:00:00-05:00")
    git("switch", "-qc", "5.8c-b")
    commit("b1", "2026-12-12T06:00:00-05:00")
    git("switch", "-qc", "5.8c-inner")   # merged into 5.8c-b, not into main: not a part
    commit("i1", "2026-12-12T06:10:00-05:00")
    git("switch", "-q", "5.8c-b")
    git("merge", "-q", "--no-ff", "-m", "Merge pull request #5 from me/5.8c-inner", "5.8c-inner",
        at="2026-12-12T06:20:00-05:00")
    git("switch", "-q", "trunk")
    git("merge", "-q", "--no-ff", "-m", "Merge 5.8c-b: a local merge (PR #8)", "5.8c-b", at="2026-12-12T07:00:00-05:00")
    git("switch", "-qc", "5.8c-c")
    commit("c1", "2026-12-12T08:00:00-05:00")
    git("update-ref", "refs/remotes/origin/main", "trunk")   # GitHub's main, as BASE names it
    return root, git


def test_a_branchs_work_is_read_from_git_merged_or_checked_out(tmp_path):
    root, git = _repo(tmp_path)
    c0 = git("rev-list", "--max-parents=0", "HEAD").strip()
    assert merged_branches(c0, root) == ["5.8c-a", "5.8c-b"]
    a = part_commits("5.8c-a", BASE, root=root)
    assert a and (a["floor"], a["merge"]) == (_at("2026-12-12T01:00:00-05:00"), _at("2026-12-12T04:00:00-05:00"))
    assert sorted(a["times"]) == [_at("2026-12-12T02:00:00-05:00"), _at("2026-12-12T03:00:00-05:00")]
    assert sorted(a["files"]) == ["a1", "a2"]
    b = part_commits("5.8c-b", BASE, root=root)
    assert b and (b["floor"], b["merge"], sorted(b["files"])) == (_at("2026-12-12T05:00:00-05:00"),
                                                                  _at("2026-12-12T07:00:00-05:00"), ["b1", "i1"])
    assert part_commits("5.8c-inner", BASE, root=root) is None and part_commits("5.8c-fake", BASE, root=root) is None
    from scripts.ledger import _merged_name
    assert _merged_name("Merge branch 'main' into 5.8c-b") is None and _merged_name("fix: x") is None
    with pytest.raises(subprocess.CalledProcessError):   # git's failure stops it, never reads as none
        merged_branches("no-such-rev", root)
    c = part_commits("5.8c-c", BASE, root=root)   # checked out, not merged: its fork from main
    assert c and (c["floor"], c["merge"], c["times"], c["files"]) == (
        _at("2026-12-12T07:00:00-05:00"), None, [_at("2026-12-12T08:00:00-05:00")], ["c1"])
    assert part_commits("5.8c-z", BASE, root=root) is None
    git("switch", "-q", "trunk")
    assert part_commits("5.8c-c", BASE, root=root) is None   # neither merged nor checked out


def test_an_unmerged_branch_is_found_from_a_detached_checkout_of_its_tip(tmp_path):
    """1b-3b-2-3: mutation.py's and suite.py's worktree is `--detach` HEAD; the record's preflight
    read 'no commits of' the branch it ran on (P58-81's class: git differs in mutmut's tree)."""
    root, git = _repo(tmp_path)
    tip = tmp_path / "tip"
    git("worktree", "add", "-q", "--detach", str(tip), "5.8c-c")
    c = part_commits("5.8c-c", BASE, root=tip)
    assert c and (c["floor"], c["merge"], c["times"], c["files"]) == (
        _at("2026-12-12T07:00:00-05:00"), None, [_at("2026-12-12T08:00:00-05:00")], ["c1"])
    # detached at another unmerged branch's tip (work past main, so a plant can't pass by an empty
    # span): not 5.8c-c's
    git("switch", "-qc", "5.8c-d", "trunk")
    (root / "d1").write_text("d1")
    git("add", "d1")
    git("commit", "-qm", "d1")
    other = tmp_path / "other"
    git("worktree", "add", "-q", "--detach", str(other), "5.8c-d")
    assert part_commits("5.8c-c", BASE, root=other) is None
    assert part_commits("5.8c-d", BASE, root=other)["files"] == ["d1"]


def test_a_detached_checkout_stays_its_branchs_after_the_branch_moves_on(tmp_path):
    """1b-3c audit (P58-67): a record's worktree is detached at the tip; a commit on the branch while
    it ran made its wall-clock test read 'no commits of' the branch, 69 min in."""
    root, git = _repo(tmp_path)
    tip = tmp_path / "tip"
    git("worktree", "add", "-q", "--detach", str(tip), "5.8c-c")
    (root / "c2").write_text("c2")
    git("add", "c2")
    git("commit", "-qm", "c2")   # the branch moves on; the worktree doesn't
    c = part_commits("5.8c-c", BASE, root=tip)
    assert c and (c["times"], c["files"]) == ([_at("2026-12-12T08:00:00-05:00")], ["c1"])
    git("worktree", "add", "-q", "--detach", str(tmp_path / "main"), "trunk")   # an ancestor with
    assert part_commits("5.8c-c", BASE, root=tmp_path / "main") is None               # no work of its own


def test_ci_finds_its_prs_branch_in_the_detached_merge_it_checks_out(tmp_path, monkeypatch):
    """actions/checkout on a PR: HEAD detached on `Merge <tip> into <main>`, no branch ref."""
    root, git = _repo(tmp_path)
    tip, main = git("rev-parse", "5.8c-c").strip(), git("rev-parse", "trunk").strip()
    git("switch", "-q", "--detach", "trunk")
    git("merge", "-q", "--no-ff", "-m", f"Merge {tip} into {main}", tip, at="2026-12-12T09:00:00-05:00")
    monkeypatch.delenv("GITHUB_HEAD_REF", raising=False)
    assert part_commits("5.8c-c", BASE, root=root) is None
    monkeypatch.setenv("GITHUB_HEAD_REF", "5.8c-c")
    c = part_commits("5.8c-c", BASE, root=root)
    assert c and (c["floor"], c["merge"], c["times"], c["files"]) == (
        _at("2026-12-12T07:00:00-05:00"), None, [_at("2026-12-12T08:00:00-05:00")], ["c1"])
    c0 = git("rev-list", "--max-parents=0", "HEAD").strip()
    assert merged_branches(c0, root) == ["5.8c-a", "5.8c-b"]   # CI's own merge is no branch
    monkeypatch.setenv("GITHUB_HEAD_REF", "5.8c-a")   # a merged one is still read from its merge
    a = part_commits("5.8c-a", BASE, root=root)
    assert a and a["merge"] == _at("2026-12-12T04:00:00-05:00")


def test_a_merge_no_pattern_reads_stops_the_count(tmp_path):
    root, git = _repo(tmp_path)
    c0 = git("rev-list", "--max-parents=0", "HEAD").strip()
    git("switch", "-q", "trunk")
    git("merge", "-q", "--no-ff", "-m", "Merge branch '5.8c-c'", "5.8c-c", at="2026-12-12T09:00:00-05:00")
    with pytest.raises(ValueError, match="Merge branch '5.8c-c'"):
        merged_branches(c0, root)


def test_a_worktree_reads_its_main_checkouts_transcripts(tmp_path):
    from scripts.ledger import checkout
    root, git = _repo(tmp_path)
    git("worktree", "add", "-q", "--detach", str(tmp_path / "wt"))
    assert checkout(tmp_path / "wt") == checkout(root) == root.resolve()


def _transcripts(home, root, files: dict[str, list[str]]):
    import json
    import os
    slug = re.sub(r"[^A-Za-z0-9]", "-", str(root.resolve()))   # git names the real path (/private/var)
    for rel, lines in files.items():
        f = home / rel.replace("SLUG", slug)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("\n".join(lines) + "\n")
    old = home / f"{slug}" / "old.jsonl"
    old.write_text(json.dumps({"timestamp": "2026-12-11T12:00:00Z", "gitBranch": "5.8c-c"}) + "\n")
    os.utime(old, (0, 0))   # touched long before the floor: never read
    return home


def test_the_transcripts_give_every_line_with_a_time_and_nothing_else(tmp_path, monkeypatch):
    root = (tmp_path / "My.Repo").resolve()   # capitals and a dot: the folder name Claude Code makes of it
    home = _transcripts(tmp_path / "projects", root, {
        "SLUG/s1.jsonl": ['{"type":"mode"}', 'not json "timestamp"',
                          '{"timestamp":"2026-12-12T13:00:00Z","gitBranch":"main"}', '{"timestamp":5}'],
        "SLUG/s1/subagents/x.jsonl": ['{"timestamp":"2026-12-12T13:30:00.5Z","gitBranch":"5.8c-c"}'],
        "SLUG--claude-worktrees-w/s2.jsonl": ['{"timestamp":"2026-12-12T12:59:00Z"}'],
        "-other-repo/s3.jsonl": ['{"timestamp":"2026-12-12T13:10:00Z","gitBranch":"5.8c-c"}']})
    slug = re.sub(r"[^A-Za-z0-9]", "-", str(root))
    with (home / slug / "s4.jsonl").open("ab") as f:   # a torn write (bytes no codec reads), then a
        f.write(b'\xff\xfe\n{"timestamp":"2026-12-12T13:00:00Z"}\n')   # line tied in time, no branch
    since = _at("2026-12-12T00:00:00-05:00")
    want = [(_at("2026-12-12T12:59:00+00:00"), None), (_at("2026-12-12T13:00:00+00:00"), None),
            (_at("2026-12-12T13:00:00+00:00"), "main"), (_at("2026-12-12T13:30:00.500000+00:00"), "5.8c-c")]
    got = transcript_points(since, root, home)
    assert got and sorted(got, key=lambda p: (p[0], p[1] or "")) == want and [p[0] for p in got] == [p[0] for p in want]
    assert transcript_points(since, root, tmp_path / "none") is None
    assert transcript_points(since, tmp_path / "Other", home) is None   # transcripts, none of this repo
    # the default is this user's ~/.claude/projects
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "user")
    (tmp_path / "user" / ".claude").mkdir(parents=True)
    (home).rename(tmp_path / "user" / ".claude" / "projects")
    assert transcript_points(since, root) == got


def test_the_tool_prints_the_parts_line_or_refuses(tmp_path):
    from scripts.ledger import clock_line
    root, _ = _repo(tmp_path)
    home = _transcripts(tmp_path / "projects", root, {"SLUG/s.jsonl": [
        '{"timestamp":"2026-12-12T12:40:00Z","gitBranch":"main"}',     # 07:40 local, after b's merge
        '{"timestamp":"2026-12-12T12:50:00Z","gitBranch":"5.8c-c"}']})
    assert clock_line(BASE, "5.8c-c", root, home) == (
        "Wall clock: 0.3 h (session start 2026-12-12 07:40 → last commit 2026-12-12 08:00)")
    with pytest.raises(SystemExit, match="^no transcript line on 5.8c-a"):
        clock_line(BASE, "5.8c-a", root, home)
    with pytest.raises(SystemExit, match="^no Claude Code transcripts for this repo on this machine: run it where the part was worked$"):
        clock_line(BASE, "5.8c-c", root, tmp_path / "none")
    with pytest.raises(SystemExit, match=r"^no commits of 5.8c-z \(merged on HEAD's line, or checked out\)$"):
        clock_line(BASE, "5.8c-z", root, home)
    # a merged part ends at its merge (5.8c-b: forked at 05:00, merged at 07:00)
    with (home / re.sub(r"[^A-Za-z0-9]", "-", str(root.resolve())) / "s.jsonl").open("a") as f:
        f.write('{"timestamp":"2026-12-12T10:30:00Z","gitBranch":"main"}\n'
                '{"timestamp":"2026-12-12T11:00:00Z","gitBranch":"5.8c-b"}\n')
    assert clock_line(BASE, "5.8c-b", root, home) == (
        "Wall clock: 1.5 h (session start 2026-12-12 05:30 → merge 2026-12-12 07:00)")


def test_a_branch_cut_before_its_forks_merge_keeps_its_first_lines(tmp_path):
    """PR #73 (D1-59 recurrence): cut from a PR's tip before that PR merged, then rebased onto the
    merge, the branch's fork moved past its own first 1.4 h. The floor reaches one merge back only
    for a branch with its own line there; the previous Part's main lines stay out."""
    from scripts.ledger import clock_line
    root, git = _repo(tmp_path)   # 5.8c-c forks at b's merge (07:00), its first parent at 05:00
    home = _transcripts(tmp_path / "projects", root, {"SLUG/s.jsonl": [
        '{"timestamp":"2026-12-12T11:00:00Z","gitBranch":"main"}',      # 06:00, before the fork
        '{"timestamp":"2026-12-12T11:30:00Z","gitBranch":"5.8c-c"}',    # 06:30: cut before 07:00
        '{"timestamp":"2026-12-12T12:50:00Z","gitBranch":"5.8c-c"}']})
    assert clock_line(BASE, "5.8c-c", root, home) == (
        "Wall clock: 2.0 h (session start 2026-12-12 06:00 → last commit 2026-12-12 08:00)")
    # no line of its own before the fork: the main line there is the previous Part's
    home2 = _transcripts(tmp_path / "p2", root, {"SLUG/s.jsonl": [
        '{"timestamp":"2026-12-12T11:30:00Z","gitBranch":"main"}',      # 06:30
        '{"timestamp":"2026-12-12T12:10:00Z","gitBranch":"5.8c-c"}']})  # 07:10
    assert clock_line(BASE, "5.8c-c", root, home2) == (
        "Wall clock: 0.8 h (session start 2026-12-12 07:10 → last commit 2026-12-12 08:00)")
    # reach is the merge fork's first parent; a plain commit's fork keeps its own time
    c, b = part_commits("5.8c-c", BASE, root=root), part_commits("5.8c-b", BASE, root=root)
    assert c["reach"] == _at("2026-12-12T05:00:00-05:00") and b["reach"] == b["floor"]
    # the window's edges: a line at reach's second is in, one at the floor's is the fork's own
    reach, floor = c["reach"], c["floor"]
    pts = [(_at("2026-12-12T04:30:00-05:00"), "main"), (reach, "5.8c-c")]
    assert session_start(pts, "5.8c-c", floor, reach) == reach   # walk-back stops at reach
    at_floor = [(_at("2026-12-12T06:30:00-05:00"), "main"), (floor, "5.8c-c")]
    assert session_start(at_floor, "5.8c-c", floor, reach) == floor
    # a checked-out branch forks from the base it is given, never local main (post-green audit:
    # a stale main is D1-59's own path)
    c0 = git("rev-list", "--max-parents=0", "HEAD").strip()
    old = part_commits("5.8c-c", c0, root=root)
    assert old and old["floor"] == _at("2026-12-12T01:00:00-05:00") and "a1" in old["files"]


def test_the_base_lives_once():
    """PR #73 (D1-59 recurrence): part_commits defaulted to `main`, the CLI and the guard's
    _tool_line to `origin/main`; a stale local main made the guard and the tool disagree."""
    import inspect

    from scripts import ledger
    assert inspect.signature(ledger.part_commits).parameters["base"].default is inspect.Parameter.empty
    assert inspect.signature(_tool_line).parameters["base"].default is ledger.BASE
    main = (ROOT / "scripts/ledger.py").read_text().split('if __name__ == "__main__":', 1)[1]
    assert "else BASE" in main and '"origin/main"' not in main and '"main"' not in main


def test_the_tool_needs_no_base_and_a_wrong_line_is_told_the_right_one(tmp_path):
    """Retro 1b-3d-2 (D1-59 recurrence): `ledger.py --wall-clock` with no base was an IndexError,
    so the Part skeleton's line was typed (12:02 for 12:41); the check's failure named the
    wrong line only. The base defaults to origin/main, and a failure carries the tool's line."""
    import sys
    r = subprocess.run([sys.executable, "scripts/ledger.py", "--wall-clock"], cwd=ROOT,
                       capture_output=True, text=True, timeout=60)
    # the line, or the tool's worded refusal (a detached checkout: "no transcript line on HEAD"),
    # never a crash (the plant run found the first form red there: P58-128's class); and the
    # default is origin/main: the same answer as naming it (review: any refusal passed before)
    assert "Traceback" not in r.stderr and (r.stdout.startswith("Wall clock: ")
                                            or r.stderr.startswith("no ")), r.stderr
    named = subprocess.run([sys.executable, "scripts/ledger.py", "--wall-clock", "origin/main"],
                           cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert (r.stdout, r.stderr) == (named.stdout, named.stderr)
    for opt in ("--output=x", "-p"):   # a short option too (post-green audit)
        bad = subprocess.run([sys.executable, "scripts/ledger.py", "--wall-clock", opt],
                             cwd=ROOT, capture_output=True, text=True, timeout=60)
        # base_ref's refusal, a usage error's 2 (ledger's own copy said 1: post-green audit, retro)
        assert bad.returncode == 2 and "is one of git's options" in bad.stderr, (opt, bad.stderr)
    root, _ = _repo(tmp_path)
    home = _transcripts(tmp_path / "projects", root, {"SLUG/s.jsonl": [
        '{"timestamp":"2026-12-12T12:40:00Z","gitBranch":"main"}',
        '{"timestamp":"2026-12-12T12:50:00Z","gitBranch":"5.8c-c"}']})
    assert _tool_line("5.8c-c", BASE, root, home) == (
        "the tool's line: Wall clock: 0.3 h (session start 2026-12-12 07:40 → last commit "
        "2026-12-12 08:00)")
    assert _tool_line("5.8c-z", BASE, root, home).startswith("the tool says: no commits of")


def test_a_line_with_words_after_it_is_not_the_tools():
    line = "Wall clock: 2.5 h (session start 2026-12-12 17:05 → merge 2026-12-12 19:35)"
    assert NEW.fullmatch(line)
    assert not NEW.fullmatch(line + ", plus ~6 h of plan mode")
    assert not NEW.fullmatch(line.replace("session start", "first commit"))
