"""The last nightlies on main in one call (retro 5.8c Part 5, P58-21): each run's date, result and
commit, how far behind main that commit is (a red on code main has since fixed is old news), its
failed jobs and tests, and each Hypothesis failure's falsifying frame. Step 0 and the post-merge
quick audit read this; the pre-push hook takes `--tests <run id>` for its warning.

    uv run python scripts/nightly.py [N]       # the last N nightlies (default 5), then the rate
    uv run python scripts/nightly.py --tests <run id>

The revert-or-fix rate (Part 6c-fixes-1b-v-2; Tan, "All Code Is Slop (Except Mine)": ~0.5% of PRs
reverted): feature PRs merged 7–37 days ago, and the fix and revert PRs docs/follows.md says follow
each one, merged within 7 days of it. Counts, not a percent: the window holds a handful. Known
limit: a squash or rebase merge leaves no merge commit, so it is never counted (#10–#16 were).
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:   # run as a script
    sys.path.insert(0, str(ROOT))
from scripts.ledger import MERGE_GITHUB as _GITHUB  # noqa: E402  (one rule: ledger's part_commits reads it too)
from scripts.ledger import MERGE_LOCAL as _LOCAL  # noqa: E402
from scripts.ledger import follows_problems, follows_rows  # noqa: E402
FOLLOWS = ROOT / "docs" / "follows.md"
WINDOW = (7, 37)   # a feature PR's age in days: old enough for its follow-ups to have landed
FOLLOW_DAYS = 7
BACKFILLED = 47    # rows up to this PR were written from the merge history (docs/follows.md)

_STAMP = re.compile(r"^[^\t]*\t[^\t]*\t\S+Z ?", re.M)   # gh's "job<TAB>step<TAB>timestamp " prefix
_FAILED = re.compile(r"^FAILED (tests/\S+)", re.M)
_DRAW = re.compile(r"^E +Draw 1:.*(?:\nE +\d+ .*)*", re.M)


def failures(log: str) -> tuple[list[str], list[str]]:
    """A `gh run view --log-failed` text → (failed test ids, sorted and unique; each Hypothesis
    "Draw 1" frame, its lines without the `E` prefix)."""
    text = _STAMP.sub("", log)
    tests = sorted(set(_FAILED.findall(text)))
    draws = list(dict.fromkeys("\n".join(re.sub(r"^E {3,}", "", ln) for ln in m.group(0).splitlines())
                               for m in _DRAW.finditer(text)))
    return tests, draws


def merges(log: str) -> list[dict]:
    """`git log --format=%cI%x1f%s%x1f%b%x1e` text → each merge's date, branch, PR and title (branch
    and PR None when its subject is neither shape). No merges at all is an error, never a rate."""
    out = []
    for entry in filter(str.strip, log.split("\x1e")):
        when, subject, body = entry.strip("\n").split("\x1f", 2)   # strip(): \x1f is whitespace to it
        day = date.fromisoformat(when[:10])
        if m := _GITHUB.match(subject):
            out.append({"date": day, "branch": m[2], "pr": int(m[1]),
                        "title": body.strip().split("\n", 1)[0]})
        elif m := _LOCAL.match(subject):
            out.append({"date": day, "branch": m[1], "pr": int(m[3]) if m[3] else None, "title": m[2]})
        else:
            out.append({"date": day, "branch": None, "pr": None, "title": subject})
    if not out:
        raise SystemExit("nightly: no merge commits on origin/main: no revert-or-fix rate")
    return out


def rate(follows: str, merged: list[dict], today: date) -> dict:
    """From docs/follows.md's text and main's merges: the feature branches merged 7–37 days ago,
    the fix and revert follow-ups each merged within 7 days of the one it follows, and the merges
    of the last 37 days no row names."""
    # a row this can't read is said, never left out of the counts (review: "feat" or "PR #45"
    # read as a clean 0, a second row for a branch overwrote the first): ledger's rule, one copy
    if bad := follows_problems(follows):
        raise SystemExit("nightly: docs/follows.md rows the rate can't read: " + "; ".join(bad))
    table = follows_rows(follows)
    names = [re.sub(r" \(#\d+\)$", "", b) for b, _, _ in table]
    rows = {n: (f, k) for n, (_, f, k) in zip(names, table)}
    by_branch = {m["branch"]: m for m in merged if m["branch"]}
    by_pr = {m["pr"]: m for m in merged if m["pr"]}
    lo, hi = today - timedelta(days=WINDOW[1]), today - timedelta(days=WINDOW[0])
    features = [b for b, (_, kind) in rows.items()
                if kind == "feature" and b in by_branch and lo <= by_branch[b]["date"] <= hi]
    follow_ups = []
    for b, (follows_pr, kind) in rows.items():
        feature = by_pr.get(int(follows_pr[1:])) if kind in ("fix", "revert") else None
        if (b in by_branch and feature
                and feature["branch"] in features
                and 0 <= (by_branch[b]["date"] - feature["date"]).days <= FOLLOW_DAYS):
            follow_ups.append({"kind": kind, "branch": b, "follows": feature["branch"],
                               "pr": by_branch[b]["pr"], "title": by_branch[b]["title"]})
    unmatched = [(f"{'#%d ' % m['pr'] if m['pr'] else ''}{m['branch']}: {m['title']}"
                  if m["branch"] else m["title"])
                 for m in merged if m["date"] >= lo and m["branch"] not in rows]
    return {"features": features, "follow_ups": follow_ups, "unmatched": unmatched}


def _print_rate() -> None:
    # main as GitHub has it: a failed fetch would print a stale rate as today's (review)
    if subprocess.run(["git", "fetch", "-q", "origin", "+refs/heads/main:refs/remotes/origin/main"],
                      cwd=ROOT).returncode:
        raise SystemExit("nightly: can't fetch origin/main: no revert-or-fix rate")
    log = subprocess.run(["git", "log", "--first-parent", "--merges", "origin/main",
                          "--format=%cI%x1f%s%x1f%b%x1e"], capture_output=True, text=True,
                         check=True, cwd=ROOT).stdout
    r = rate(FOLLOWS.read_text(), merges(log), date.today())
    fixes = sum(f["kind"] == "fix" for f in r["follow_ups"])
    print(f"\nrevert-or-fix rate (feature PRs merged {WINDOW[0]}–{WINDOW[1]} days ago; follow-ups "
          f"within {FOLLOW_DAYS} days; rows up to #{BACKFILLED} backfilled from the merge history):")
    if not r["features"]:
        print(f"  no feature PR merged {WINDOW[0]}–{WINDOW[1]} days ago: no rate")
    else:
        print(f"  {len(r['features'])} features, {fixes} fixes, {len(r['follow_ups']) - fixes} reverts")
    for f in r["follow_ups"]:
        print(f"  {f['kind']:6} {'#%d ' % f['pr'] if f['pr'] else ''}{f['branch']} → {f['follows']}: "
              f"{f['title']}")
    if r["unmatched"]:
        print(f"  unmatched in the last {WINDOW[1]} days: {len(r['unmatched'])} (no docs/follows.md row)")
        for u in r["unmatched"]:
            print(f"    {u}")


BOUNDS = ROOT / "docs" / "measurements" / "bounds.json"
_CALL = re.compile(r"(\d+(?:\.\d+)?)s call\s+(tests/\S+)")
DURATIONS_MIN = 1.0   # ci.yml's --durations-min: a call not in the log took less


def durations(log: str) -> dict[str, float]:
    """Each test's longest call in a CI log (`--durations=0 --durations-min=1.0`), by node id."""
    out: dict[str, float] = {}
    for s, test in _CALL.findall(log):
        out[test] = max(out.get(test, 0.0), float(s))
    return out


def unfinished(log: str) -> list[str]:
    """The backend shards in a CI log that never printed pytest's durations (cut, or timed out):
    their tests are absent, and an absent test reads as under DURATIONS_MIN."""
    jobs, done = set(), set()
    for line in log.splitlines():
        job = line.split("\t", 1)[0]
        if job.startswith("backend"):
            jobs.add(job)
            if "slowest durations" in line:
                done.add(job)
    return sorted(jobs - done)


def over_bound(bounds: list[dict], calls: dict[str, float], *, every: dict[str, float]) -> list[str]:
    """Each bound under 2× the longest recorded call of the tests it bounds (`by`: node-id prefixes,
    "*" every test; a test absent from the log took under DURATIONS_MIN). Part 2-tools (P58-107: a
    bound sized in one environment, then too short in another): CI's own durations, every Step 0.
    `calls` is the nightly's (the other environment, for the named tests); a "*" bound reads
    `every`, a push run's: the nightly's property tests run under conftest's own scaled bound, so
    pytest's per-test one never applies to them there (1b-3d-1: 900 s "under" 4442.8 s)."""
    out = []
    for b in bounds:
        if not (by := b.get("by")):
            continue
        took = [s for t, s in (every if "*" in by else calls).items()
                if "*" in by or any(t.startswith(p) for p in by)]
        worst = max(took, default=DURATIONS_MIN)
        if b["value"] < 2 * worst:
            out.append(f"{b['name']}: {b['value']} {b['unit']} is under 2× CI's {worst:g} s")
    return out


def _out(*cmd: str) -> str:
    return subprocess.run(cmd, capture_output=True, text=True, check=False).stdout


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("n", nargs="?", type=int, default=5)
    ap.add_argument("--tests", metavar="RUN_ID", help="print one run's failed tests, space-joined")
    ap.add_argument("--bounds", metavar="RUN_ID", help="check bounds.json's named bounds on one run")
    ap.add_argument("--push", metavar="RUN_ID", help="with --bounds: the push run the per-test bound reads")
    a = ap.parse_args()
    if a.tests:
        print(" ".join(failures(_out("gh", "run", "view", a.tests, "--log-failed"))[0]))
        return
    if a.bounds:
        _print_bounds(a.bounds, a.push)   # never the nightly's calls for the per-test bound
        return
    _out("git", "fetch", "-q", "origin", "main")
    runs = json.loads(_out("gh", "run", "list", "--branch", "main", "--event", "schedule", "--limit",
                           str(a.n), "--json", "databaseId,createdAt,conclusion,headSha") or "[]")
    for r in runs:
        rid, sha = str(r["databaseId"]), r["headSha"]
        behind = _out("git", "rev-list", "--count", f"{sha}..origin/main").strip() or "?"
        print(f"{r['createdAt'][:10]}  {r['conclusion'] or 'running':9} {sha[:7]} "
              f"({behind} commits behind main)  run {rid}")
        if r["conclusion"] != "failure":
            continue
        jobs = json.loads(_out("gh", "run", "view", rid, "--json", "jobs") or '{"jobs": []}')["jobs"]
        print("  jobs:", ", ".join(j["name"] for j in jobs if j["conclusion"] == "failure"))
        tests, draws = failures(_out("gh", "run", "view", rid, "--log-failed"))
        for t in tests:
            print("  test:", t)
        for d in draws:
            print("  " + d.replace("\n", "\n  "))
    if done := next((r for r in runs if r["conclusion"]), None):   # a running one has no log yet
        # a merge's push cancels the push run before it (ci.yml's concurrency): a successful one
        push = json.loads(_out("gh", "run", "list", "--branch", "main", "--event", "push", "--status",
                               "success", "--limit", "1", "--json", "databaseId") or "[]")
        _print_bounds(str(done["databaseId"]), str(push[0]["databaseId"]) if push else None)
    _print_rate()
    print(disk_line(shutil.disk_usage(tempfile.gettempdir()).free / 2**30))   # where mutation.py asks


def disk_line(free_gb: float) -> str:
    """Step 0's disk, against what a record needs (retro 1b-3d-1: found short only when one ran)."""
    from scripts.mutation import MIN_FREE_GB
    return (f"disk: {free_gb:.1f} GB free" + ("" if free_gb >= MIN_FREE_GB else
            f": SHORT, a record placing mutants needs {MIN_FREE_GB} GB (scripts/mutation.py)"))


def _calls(rid: str) -> dict[str, float] | None:
    """A run's call durations, or None after saying why they can't be read."""
    log = _out("gh", "run", "view", rid, "--log")
    if not (calls := durations(log)):
        print(f"bounds: run {rid} printed no durations (an older ci.yml, or no log from gh): unchecked")
        return None
    if cut := unfinished(log):
        print(f"bounds: run {rid}: {', '.join(cut)} printed no durations (cut short): unchecked")
        return None
    return calls


def _print_bounds(rid: str, push_rid: str | None) -> None:
    """The named bounds against run `rid`, the per-test ("*") bound against `push_rid` (`--bounds
    RUN_ID --push RUN_ID`). Each pair is checked on its own: a run that can't be read leaves only
    its own bounds unchecked, said (review: one cut push log hid the nightly's). An empty group is
    said too, never a vacuous "each at 2×" (post-green audit)."""
    bounds = json.loads(BOUNDS.read_text())["bounds"]
    star = [b for b in bounds if "*" in b.get("by", [])]
    if push_rid is None:
        print("bounds: no successful push run on main (or no --push): the per-test bound unchecked")
    calls = _calls(rid)
    every = calls if push_rid == rid else _calls(push_rid) if push_rid else None
    for label, some, got in ((f"run {rid}", [b for b in bounds if b not in star], calls),
                             (f"push run {push_rid}, the per-test bound", star, every)):
        if got is None:
            continue
        if not some:
            print(f"bounds: {label}: bounds.json names none to check")
            continue
        bad = over_bound(some, got, every=got)
        print(f"bounds: {label}: " + ("each at 2× CI's durations" if not bad else "UNDER 2×:"))
        for line in bad:
            print("  " + line)


if __name__ == "__main__":
    main()
