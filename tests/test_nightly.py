"""The revert-or-fix rate (Part 6c-fixes-1b-v-2; Tan, "All Code Is Slop (Except Mine)": ~0.5% of
PRs reverted): feature PRs merged 7–37 days ago, and the fix and revert PRs that follow each one
within 7 days, from docs/follows.md and main's merge commits."""
import re
from datetime import date

import pytest

from scripts.nightly import merges, rate

SEP, END = "\x1f", "\x1e"


def _log(*entries: tuple[str, str, str]) -> str:
    """`git log --format=%cI%x1f%s%x1f%b%x1e` text for (iso date, subject, body)."""
    return "".join(f"{d}{SEP}{s}{SEP}{b}{END}\n" for d, s, b in entries)


def test_both_merge_subjects_this_repo_has_are_read():
    got = merges(_log(
        ("2026-12-09T14:08:22-05:00", "Merge pull request #48 from nikhilreddy00/5.8c-1b-v-1",
         "5.8c 1b-v-1: a weakened test needs its reason\n\nmore"),
        ("2026-11-10T20:36:04-05:00", "Merge 5-7b-2a: Window, KPIValue (PR #7)", "body"),
        ("2026-11-05T17:24:45-05:00", "Merge retro-domain-5: $0 gates", "body"),
        ("2026-11-04T10:00:00-05:00", "Merge branch 'main' into x", "")))
    assert got == [
        {"date": date(2026, 12, 9), "branch": "5.8c-1b-v-1", "pr": 48,
         "title": "5.8c 1b-v-1: a weakened test needs its reason"},
        {"date": date(2026, 11, 10), "branch": "5-7b-2a", "pr": 7, "title": "Window, KPIValue"},
        {"date": date(2026, 11, 5), "branch": "retro-domain-5", "pr": None, "title": "$0 gates"},
        {"date": date(2026, 11, 4), "branch": None, "pr": None, "title": "Merge branch 'main' into x"}]


def test_no_merges_is_refused_never_read_as_a_zero_rate():
    with pytest.raises(SystemExit, match="no merge commits"):
        merges("")


TABLE = """\
| branch | follows | kind |
|---|---|---|
| feat-a (#10) | — | feature |
| feat-a-fix (#11) | #10 | fix |
| feat-a-late (#12) | #10 | fix |
| feat-a-retro (#13) | #10 | retro |
| feat-b (#20) | — | feature |
| feat-b-revert | #20 | revert |
| feat-old (#30) | — | feature |
| feat-new (#40) | — | feature |
"""
TODAY = date(2026, 12, 31)


def _m(branch, pr, day, title="t"):
    return {"date": date(2026, 12, day), "branch": branch, "pr": pr, "title": title}


MERGES = [
    _m("feat-a", 10, 24),             # 7 days ago: in
    _m("feat-a-fix", 11, 25, "fix a"),
    _m("feat-a-late", 12, 31),        # 7 days after feat-a: still counted
    _m("feat-a-retro", 13, 25),       # a retro is no fix
    {"date": date(2026, 11, 24), "branch": "feat-b", "pr": 20, "title": "b"},   # 37 days ago: in
    {"date": date(2026, 12, 1), "branch": "feat-b-revert", "pr": 21, "title": "revert b"},  # no (#N) in its row
    {"date": date(2026, 11, 23), "branch": "feat-old", "pr": 30, "title": "old"},   # 38 days: out
    _m("feat-new", 40, 25),           # 6 days ago: out
    _m("stray", 41, 26, "a merge with no row"),
    _m(None, None, 27, "Merge branch 'main' into x"),
    _m("local-merge", None, 28, "a local merge with no PR"),
]


def test_the_rate_counts_feature_prs_in_the_window_and_their_follow_ups_within_seven_days():
    got = rate(TABLE, MERGES, TODAY)
    assert got["features"] == ["feat-a", "feat-b"]
    assert [(f["kind"], f["branch"], f["follows"]) for f in got["follow_ups"]] == [
        ("fix", "feat-a-fix", "feat-a"), ("fix", "feat-a-late", "feat-a"),
        ("revert", "feat-b-revert", "feat-b")]
    assert got["unmatched"] == ["#41 stray: a merge with no row", "Merge branch 'main' into x",
                                "local-merge: a local merge with no PR"]


def test_a_follow_up_eight_days_later_is_not_counted():
    late = [m | {"date": date(2027, 1, 1)} if m["branch"] == "feat-a-late" else m for m in MERGES]
    assert "feat-a-late" not in [f["branch"] for f in rate(TABLE, late, TODAY)["follow_ups"]]


def test_a_fix_to_a_feature_outside_the_window_or_merged_before_it_is_not_counted():
    """Review: a fix to a feature merged 6 days ago counts against no counted feature; a fix
    merged before the PR it follows is a row error, not a follow-up."""
    table = TABLE + "| feat-new-fix (#42) | #40 | fix |\n| early-fix (#43) | #10 | fix |\n"
    merged = MERGES + [_m("feat-new-fix", 42, 26), _m("early-fix", 43, 23)]
    got = [f["branch"] for f in rate(table, merged, TODAY)["follow_ups"]]
    assert "feat-new-fix" not in got and "early-fix" not in got and "feat-a-fix" in got


@pytest.mark.parametrize("row, said", [
    ("| odd (#50) | — | feat |", "odd: kind 'feat'"),
    ("| odd (#50) | PR #10 | fix |", "odd: follows 'PR #10', not #<PR>"),
    ("| odd (#50) | — | revert |", "odd: follows '—', not #<PR>"),
    ("| feat-a | — | feature |", "feat-a: two rows"),
])
def test_a_row_the_rate_cant_read_stops_it_never_reads_as_zero(row, said):
    with pytest.raises(SystemExit, match=re.escape(said)):
        rate(TABLE + row + "\n", MERGES, TODAY)


def test_the_committed_follows_table_is_one_the_rate_can_read():
    """1b-3d-1 (N2): the evidence gate took a `fix` row following `—` that the rate refused, so the
    rate stopped printing at Step 0. The rule is ledger.follows_problems, read here on the table
    itself, so the PR that adds a row the rate can't read fails CI."""
    from scripts.ledger import ROOT, follows_problems
    assert follows_problems((ROOT / "docs" / "follows.md").read_text()) == []


@pytest.mark.parametrize("table, said", [
    ("| branch | follows | kind |\n|---|---|---|\n| a | — |\n", "a: 2 cells, not 3"),
    ("no table here\n", "no `| branch | follows | kind |` table"),
    ("| branch | follows | kind |\n|---|---|---|\n| a | — | fix |\n", "a: follows '—', not #<PR>"),
    ("| branch | follows | kind |\n| a | #1 | fix |\n", "no |---| row under the header"),
    ("| branch | follows | kind |\n|---|---|---|\n", "no rows"),   # never a clean zero
    ("| branch | follows | kind |\n|---|---|---|\n|\n", "?: 0 cells, not 3"),   # a bare `|` line
])
def test_a_follows_table_the_rate_cant_parse_is_said(table, said):
    from scripts.ledger import follows_problems
    assert follows_problems(table) == [said]


def test_a_github_merge_with_no_body_has_an_empty_title():
    got = merges(_log(("2026-12-09T14:08:22-05:00", "Merge pull request #48 from o/b", "")))
    assert got == [{"date": date(2026, 12, 9), "branch": "b", "pr": 48, "title": ""}]


def test_an_unmerged_follow_up_row_is_not_counted():
    open_ = [m for m in MERGES if m["branch"] != "feat-a-fix"]
    assert "feat-a-fix" not in [f["branch"] for f in rate(TABLE, open_, TODAY)["follow_ups"]]
