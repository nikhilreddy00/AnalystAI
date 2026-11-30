"""The last nightlies on main in one call (retro 5.8c Part 5, P58-21): each run's date, result and
commit, how far behind main that commit is (a red on code main has since fixed is old news), its
failed jobs and tests, and each Hypothesis failure's falsifying frame. Step 0 and the post-merge
quick audit read this; the pre-push hook takes `--tests <run id>` for its warning.

    uv run python scripts/nightly.py [N]       # the last N nightlies (default 5)
    uv run python scripts/nightly.py --tests <run id>
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess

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


def _out(*cmd: str) -> str:
    return subprocess.run(cmd, capture_output=True, text=True, check=False).stdout


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("n", nargs="?", type=int, default=5)
    ap.add_argument("--tests", metavar="RUN_ID", help="print one run's failed tests, space-joined")
    a = ap.parse_args()
    if a.tests:
        print(" ".join(failures(_out("gh", "run", "view", a.tests, "--log-failed"))[0]))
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


if __name__ == "__main__":
    main()
