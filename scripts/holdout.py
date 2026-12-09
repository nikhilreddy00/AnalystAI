"""Blind holdout plants for the evidence gate, and merged PR ranges to measure it on (retro 1b-v-1).

    uv run python scripts/holdout.py run <dir> [--at REV]   # exit 1 when any plant isn't as expected
    uv run python scripts/holdout.py prs [N]                 # the last N merged PRs: number base head

A holdout (StrongDM: scenarios kept from the coding agent) is written by an agent that never sees
the code. Its brief: write `NN-<slug>.patch` files that `git apply` on REV, each adding a
`docs/follows.md` row, and `expect.json` = {"NN-<slug>.patch": [["<key>", "<kind>"], …]} ([] for a
free change); report ONLY the file names and their `shasum`, never what a case tests (1b-v-1: the
report's one-line summaries un-blinded the run). `run` applies each patch at REV with this
checkout's scripts/, runs ci.yml's own evidence command on it, and compares with expect.json, by
patch name only: the cases stay unread until a reviewer opens them.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:   # run as a script
    sys.path.insert(0, str(ROOT))
from scripts.push_checks import CI_STEPS  # noqa: E402

FINDING = re.compile(r"^- `(?P<key>[^`]+)` \((?P<kind>[^)]+)\): <why>$", re.M)
ENV = {"GIT_AUTHOR_NAME": "holdout", "GIT_AUTHOR_EMAIL": "holdout@local", "GIT_COMMITTER_NAME": "holdout",
       "GIT_COMMITTER_EMAIL": "holdout@local", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def ci_command() -> str:
    """ci.yml's own evidence step, by its text (the canary's)."""
    return next(k for k in CI_STEPS if "push_checks.py evidence" in k)


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True,
                          env={**os.environ, **ENV}).stdout


def run_one(patch: Path, at: str, root: Path = ROOT) -> tuple[int, set[tuple[str, str]]]:
    """(exit code, findings) of ci.yml's evidence command on `patch` applied at `at`."""
    with tempfile.TemporaryDirectory() as tmp:
        clone = Path(tmp) / "c"
        subprocess.run(["git", "clone", "-q", "--shared", "--no-checkout", str(root), str(clone)], check=True)
        _git(clone, "checkout", "-q", "--detach", at)
        for py in (root / "scripts").glob("*.py"):   # this checkout's gate, committed or not
            shutil.copy(py, clone / "scripts" / py.name)
        _git(clone, "add", "-A")
        _git(clone, "commit", "-q", "--allow-empty", "-m", "holdout base")
        _git(clone, "update-ref", "refs/remotes/origin/main", "HEAD")
        _git(clone, "apply", str(patch.resolve()))
        _git(clone, "add", "-A")
        _git(clone, "commit", "-q", "-m", "holdout plant")
        env = {**os.environ, **ENV, "HEAD_SHA": _git(clone, "rev-parse", "HEAD").strip(),
               "GITHUB_EVENT_NAME": "pull_request", "UV_PROJECT_ENVIRONMENT": str(root / ".venv"),
               "UV_NO_SYNC": "1"}   # the real .venv, never synced from the clone
        env.pop("VIRTUAL_ENV", None)
        out = subprocess.run(["bash", "-c", ci_command()], cwd=clone, env=env, capture_output=True, text=True)
        return out.returncode, {(m["key"], m["kind"]) for m in FINDING.finditer(out.stdout)}


def judge(code: int, got: set[tuple[str, str]], want: list[list[str]]) -> bool:
    """As expected: the same findings, and red exactly when any is expected."""
    return got == {tuple(w) for w in want} and (code == 1) == bool(want)


def run(directory: Path, at: str) -> int:
    expect = json.loads((directory / "expect.json").read_text())
    patches = sorted(directory.glob("*.patch"))
    missing = sorted(set(expect) ^ {p.name for p in patches})
    if missing:
        print(f"holdout: expect.json and the patches disagree: {', '.join(missing)}")
        return 2
    bad = 0
    for p in patches:
        code, got = run_one(p, at)
        ok = judge(code, got, expect[p.name])
        bad += not ok
        print(f"{p.name.split('-')[0]}: {'as expected' if ok else 'NOT as expected'} (exit {code}, {len(got)} findings)")
    print(f"holdout: {len(patches) - bad}/{len(patches)} as expected")
    return 1 if bad else 0


def prs(n: int, root: Path = ROOT) -> list[tuple[int, str, str]]:
    """(PR number, base, head) of the last n PRs merged to main, base = where the branch left main.
    origin/main, never main: CI's checkout has no local main branch (its first run said so)."""
    out = []
    for line in _git(root, "log", "--first-parent", "--merges", "origin/main", "--format=%H %P %s").splitlines():
        sha, *parents_and_subject = line.split(" ")
        m = re.search(r"Merge pull request #(\d+)", line)
        if not m or len(parents_and_subject) < 3:
            continue
        first, second = parents_and_subject[0], parents_and_subject[1]
        out.append((int(m[1]), _git(root, "merge-base", first, second).strip()[:7], second[:7]))
        if len(out) == n:
            break
    return out


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("directory", type=Path)
    r.add_argument("--at", default="origin/main")
    p = sub.add_parser("prs")
    p.add_argument("n", nargs="?", type=int, default=10)
    a = ap.parse_args(argv)
    if a.cmd == "run":
        return run(a.directory, a.at)
    for number, base, head in prs(a.n):
        print(f"#{number} {base} {head}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
