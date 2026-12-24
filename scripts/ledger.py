"""Query docs/retro-ledger.md: a session's Step 0 rows without reading the whole ledger
(retro 5.7b-3: ~75k characters read for one table's worth of rows).

    uv run python scripts/ledger.py --class C8                  # every C8 row
    uv run python scripts/ledger.py --min-recurrences 2 --files guardrails.py agents/insight_agent.py
    uv run python scripts/ledger.py --unenforced --wide          # whole cells, not cut

Filters combine (AND); --files keeps a row naming any file's path or basename (the branch's own:
--files $(git diff --name-only origin/main...))."""
import argparse
import re
import sys
from pathlib import Path

LEDGER = Path(__file__).resolve().parents[1] / "docs" / "retro-ledger.md"
COLUMNS = ["id", "class", "domain(s)", "finding", "fix", "enforced-by", "recurrences"]


def tables(text: str) -> list[list[list[str]]]:
    """Each markdown table: its rows' cells (header and separator rows included)."""
    out, cur = [], []
    for line in text.splitlines() + [""]:
        if line.startswith("|"):
            cur.append([c.strip() for c in re.split(r"(?<!\\)\|", line.strip())[1:-1]])
        elif cur:
            out.append(cur)
            cur = []
    return out


FOLLOWS_KINDS = ("feature", "fix", "retro", "proof", "revert")   # docs/follows.md's list


def follows_rows(text: str) -> list[list[str]] | None:
    """docs/follows.md's `| branch | follows | kind |` rows (header and separator out), or None."""
    table = next((t for t in tables(text) if t[0] == ["branch", "follows", "kind"]), None)
    return None if table is None else table[2:]


def follows_problems(text: str) -> list[str]:
    """THE follows-row rule (1b-3d-1, N2: the evidence gate took rows the rate refused): each row
    three cells, one row per branch (a ` (#n)` suffix aside), a kind from the list, and a fix or
    revert naming the `#<PR>` it follows. scripts/nightly.py's rate and tests/test_nightly.py read it."""
    if (table := follows_rows(text)) is None:
        return ["no `| branch | follows | kind |` table"]
    head = next(t for t in tables(text) if t[0] == ["branch", "follows", "kind"])
    if len(head) < 2 or not all(re.fullmatch(r":?-+:?", c) for c in head[1]):
        return ["no |---| row under the header"]   # else the first row is read as the separator
    if not table:
        return ["no rows"]
    if bad := [f"{r[0] if r else '?'}: {len(r)} cells, not 3" for r in table if len(r) != 3]:
        return bad
    names = [re.sub(r" \(#\d+\)$", "", b) for b, _, _ in table]
    kinds = dict(zip(names, ((f, k) for _, f, k in table)))
    bad = [f"{b}: two rows" for b in sorted(set(names)) if names.count(b) > 1]
    bad += [f"{b}: kind {k!r}" for b, (_, k) in kinds.items() if k not in FOLLOWS_KINDS]
    bad += [f"{b}: follows {f!r}, not #<PR>" for b, (f, k) in kinds.items()
            if k in ("fix", "revert") and not re.fullmatch(r"#\d+", f)]
    return bad


def rows(text: str) -> list[dict]:
    found = [t for t in tables(text) if t[0] == COLUMNS]
    assert len(found) == 1, f"expected one table with columns {COLUMNS}"
    return [dict(zip(COLUMNS, r)) for r in found[0][2:]]


def select(rs: list[dict], cls: str | None = None, min_rec: int = 0,
           files: list[str] | None = None, unenforced: bool = False) -> list[dict]:
    names = {n for f in files or [] for n in (f, Path(f).name)}
    return [r for r in rs
            if (cls is None or r["class"] == cls) and int(r["recurrences"]) >= min_rec
            and (not unenforced or r["enforced-by"] == "unenforced")
            and (not names or any(n in " ".join(r.values()) for n in names))]


def unledgered_retro(subject: str, files: list[str]) -> bool:
    """THE rule: a commit whose subject names a retro changes the ledger (its fix is a row with a
    check, or prose that comes back). Read by the commit-msg hook and the history test."""
    return bool(re.search(r"\bretro\b", subject, re.I)) and "docs/retro-ledger.md" not in files


# what is not product: everything else is (fail-safe, as push_checks.NO_UI: a new top-level
# folder is product without anyone listing it; PR #40 review: an allow list missed worker/,
# sandbox/, prompts/, semantic_layer.py and frontend/). A different question from
# push_checks.NO_UI ("can this move what the browser shows"), so a different list.
NOT_PRODUCT = ("docs/", "tests/", "scripts/", "evals/cases/", "evals/reports/", ".claude/",
               ".githooks/", ".github/", "uv.lock", "pyproject.toml")
SITES = ("Readers", "Producers", "Removers", "Default")


# 1b-v-1 (round-1 red team #10): files that never change what the product does, by name (never a
# pattern: `.dockerignore` changes the image), and test files wherever they live
NOT_PRODUCT_FILES = (".gitignore", ".gitleaksignore", ".env.example")
TEST_FILE = re.compile(r"(^frontend/e2e/|\.(test|spec)\.[jt]sx?$)")


def product(path: str) -> bool:
    """A path whose change can move what the product does (a root-level .md is a doc)."""
    return not (path.startswith(NOT_PRODUCT) or path in NOT_PRODUCT_FILES or TEST_FILE.search(path)
                or ("/" not in path and path.endswith(".md")))


def missing_sites(subject: str, files: list[str], body: str) -> list[str]:
    """THE rule (retro 5.8c Part 6b, D1-38): a fix to product code names, in its body, who reads
    the rule, who else produces the state, what can remove or rewrite it, and which way it fails
    when it can't tell ('none' is an answer). The sites a fix leaves out are the next finding."""
    if not re.match(r"(hot)?fix\b", subject, re.I) or not any(map(product, files)):
        return []
    return [s for s in SITES if not re.search(rf"^{s}:[ \t]*\S", body, re.M)]


def commit_msg(path: str) -> int:
    """The commit-msg hook: refuse a retro subject whose commit leaves the ledger untouched, and a
    product fix that doesn't name its sites."""
    import subprocess
    text = Path(path).read_text()
    subject = text.splitlines()[0] if text.strip() else ""
    staged = subprocess.run(["git", "diff", "--cached", "--name-only"], capture_output=True,
                            text=True, check=True).stdout.split()
    if unledgered_retro(subject, staged):
        print("commit-msg: the subject names a retro: stage its docs/retro-ledger.md row (or reword "
              "the subject; tests/test_retro_ledger.py reads every commit since the ledger)")
        return 1
    if missing := missing_sites(subject, staged, text):
        print(f"commit-msg: a product fix names its sites, one line each ('none' is an answer): "
              f"{', '.join(f'{s}:' for s in missing)} (CODING_STANDARDS.md: a fix lists its readers, producers, removers and default)")
        return 1
    return 0


ROOT = LEDGER.parents[1]
# the two merge subjects main has: GitHub's, and a local `git merge` with its own message
MERGE_GITHUB = re.compile(r"^Merge pull request #(\d+) from [^/\s]+/(\S+)$")
MERGE_LOCAL = re.compile(r"^Merge (?!branch ')([^\s:]+): (.*?)(?: \(PR #(\d+)\))?$")
# an idle gap this long ends a session: plan reviews waited 77 min, the break before 1b-v-2 150
SESSION_GAP_MIN = 90
BASE = "origin/main"   # an unmerged part's base, the one copy (local main is never updated here)


def _git(root: Path, *args: str) -> str:
    import subprocess
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                          check=True).stdout


def _when(iso: str):
    from datetime import datetime
    return datetime.fromisoformat(iso.strip())


def note_parts(text: str) -> list[str]:
    """Each `## Part` section of a session note (retro 1b-v-2: checks read only a file's first)."""
    return re.split(r"(?m)^(?=## Part )", text)[1:]


# actions/checkout's PR ref: a merge of the PR's tip into main that main never holds
MERGE_CI = re.compile(r"^Merge [0-9a-f]{40} into [0-9a-f]{40}$")


def _merged_name(subject: str) -> str | None:
    """The branch a merge subject names (GitHub's or a local one), else None."""
    if m := MERGE_GITHUB.match(subject):
        return m.group(2)
    return m.group(1) if (m := MERGE_LOCAL.match(subject)) else None


def merged_branches(since: str, root: Path = ROOT) -> list[str]:
    """Branches merged on HEAD's first-parent line after `since`, oldest first. A merge subject
    no pattern reads raises (a branch dropped there would owe no Part); CI's own PR merge is skipped."""
    out = []
    for s in reversed(_git(root, "log", "--first-parent", "--merges", "--format=%s", f"{since}..HEAD").splitlines()):
        if b := _merged_name(s):
            out.append(b)
        elif not MERGE_CI.match(s):
            raise ValueError(f"a merge subject no pattern reads: {s!r}")
    return out


def _span(root: Path, base: str, tip: str, merged) -> dict | None:
    """The work on `tip` since it forked from `base`: `floor` the fork's time (the session can't
    start before it), `times`, `files`, and `merge` as given."""
    fork = _git(root, "merge-base", base, tip).strip()
    times = _git(root, "log", "--format=%cI", f"{fork}..{tip}").split()
    if not times:
        return None
    # `reach`: a merge fork's first parent, for a branch cut from a PR's tip before that merge and
    # rebased onto it (PR #73: its first 1.4 h fell before the fork); session_start decides
    parents = _git(root, "log", "-1", "--format=%P", fork).split()
    at = parents[0] if len(parents) > 1 else fork
    return {"floor": _when(_git(root, "log", "-1", "--format=%cI", fork)),
            "reach": _when(_git(root, "log", "-1", "--format=%cI", at)), "merge": merged,
            "times": [_when(t) for t in times], "files": _git(root, "diff", "--name-only", f"{fork}...{tip}").split()}


def part_commits(branch: str, base: str, root: Path = ROOT) -> dict | None:
    """A branch's work in git (`_span`). A merged branch is found by its merge subject on HEAD's
    line (no branch ref needed: CI has none); an unmerged one when checked out, or in CI's checkout
    of its PR (a detached merge of the tip into main, GITHUB_HEAD_REF naming the branch)."""
    import os
    for line in _git(root, "log", "--first-parent", "--merges", "--format=%P\x1f%cI\x1f%s").splitlines():
        parents, when, subject = line.split("\x1f")
        if _merged_name(subject) == branch:
            p1, p2 = parents.split()   # a PR's merge has two parents
            return _span(root, p1, p2, _when(when))
    head = _git(root, "rev-parse", "--abbrev-ref", "HEAD").strip()
    # or a detached checkout on its line (1b-3b-2-3: mutation.py's and suite.py's worktrees; 1b-3c:
    # the branch may move on while a record runs, so its tip need not be HEAD any more)
    if head == branch or head == "HEAD" and branch in _git(
            root, "branch", "--contains", "HEAD", "--format=%(refname:short)").split():
        return _span(root, base, "HEAD", None)
    if head == "HEAD" and os.environ.get("GITHUB_HEAD_REF") == branch \
            and MERGE_CI.match(_git(root, "log", "-1", "--format=%s").strip()):
        return _span(root, "HEAD^1", "HEAD^2", None)
    return None


def checkout(root: Path = ROOT) -> Path:
    """The main checkout a worktree belongs to: Claude Code names its transcript folder by it."""
    return Path(_git(root, "rev-parse", "--path-format=absolute", "--git-common-dir").strip()).parent


def transcript_points(since, root: Path | None = None, home: Path | None = None) -> list | None:
    """(time, git branch) of every Claude Code transcript line for the repo at `root` (default:
    this one's main checkout; its worktrees and subagents included) from files touched since
    `since`, by time; None where this machine keeps none for it (CI, AWS). The session is not in
    git: plan mode runs before the first commit."""
    import json
    home = home or Path.home() / ".claude" / "projects"
    dirs = list(home.glob(re.sub(r"[^A-Za-z0-9]", "-", str(root or checkout())) + "*"))   # none if no home
    if not dirs:
        return None
    out = []
    for d in dirs:
        for f in d.rglob("*.jsonl"):
            if f.stat().st_mtime < since.timestamp():
                continue
            for ln in f.open(errors="replace"):
                if '"timestamp"' not in ln:
                    continue
                try:
                    rec = json.loads(ln)
                except ValueError:
                    continue
                if isinstance(ts := rec.get("timestamp"), str):
                    out.append((_when(ts), rec.get("gitBranch")))   # 3.11 reads the Z
    return sorted(out, key=lambda p: p[0])


def session_start(points: list, branch: str, floor, reach=None):
    """When the work on `branch` began: its first transcript line, back over the lines just before
    it (main's: plan mode and the brief run there) until an idle gap of SESSION_GAP_MIN, another
    branch's work, or `floor` (the merge before it). `reach` (`_span`) is the floor instead when
    the branch has a line before `floor`. None: no line on the branch."""
    from datetime import timedelta
    gap = timedelta(minutes=SESSION_GAP_MIN)
    if reach and any(b == branch and reach <= t < floor for t, b in points):
        floor = reach
    i = next((n for n, (t, b) in enumerate(points) if b == branch and t >= floor), None)
    if i is None:
        return None
    while i and points[i][0] - points[i - 1][0] < gap and points[i - 1][0] >= floor \
            and points[i - 1][1] in (branch, "main", None):   # ponytail: a transcript's label of
        # the user's trunk checkout, no git ref; a trunk renamed from main needs its name here
        i -= 1
    return points[i][0]


def wall_clock(start, end, label: str) -> str:
    """A session note's `Wall clock:` line (D1-59: typed by hand it was wrong ten times): from the
    session's start to `label` (merge or last commit), in the commits' zone, hours as the printed
    minutes' span."""
    start = start.astimezone(end.tzinfo).replace(second=0, microsecond=0)
    end = end.replace(second=0, microsecond=0)
    hours = (end - start).total_seconds() / 3600
    return (f"Wall clock: {hours:.1f} h (session start {start:%Y-%m-%d %H:%M} → "
            f"{label} {end:%Y-%m-%d %H:%M})")


def clock_line(base: str, branch: str, root: Path = ROOT, home: Path | None = None) -> str:
    """The line for a part, from git and this machine's transcripts; SystemExit when either is
    missing (never a guess)."""
    got = part_commits(branch, base, root)
    if not got:
        raise SystemExit(f"no commits of {branch} (merged on HEAD's line, or checked out)")
    points = transcript_points(got["reach"], checkout(root), home)
    if points is None:
        raise SystemExit("no Claude Code transcripts for this repo on this machine: run it where the part was worked")
    start = session_start(points, branch, got["floor"], got["reach"])
    if start is None:
        raise SystemExit(f"no transcript line on {branch} after {got['floor']}")
    end, label = (got["merge"], "merge") if got["merge"] else (max(got["times"]), "last commit")
    return wall_clock(start, end, label)


def main() -> int:
    if sys.argv[1:2] == ["--commit-msg"]:
        return commit_msg(sys.argv[2])
    ap = argparse.ArgumentParser()
    ap.add_argument("--class", dest="cls", help="C0-C9 or a process theme A-G")
    ap.add_argument("--min-recurrences", type=int, default=0)
    ap.add_argument("--files", nargs="+", help="rows naming any of these files")
    ap.add_argument("--unenforced", action="store_true", help="prose-only rows")
    ap.add_argument("--wide", action="store_true", help="whole cells (default: cut to 160)")
    args = ap.parse_args()
    got = select(rows(LEDGER.read_text()), args.cls, args.min_recurrences, args.files,
                 args.unenforced)
    def cut(s):
        return s if args.wide or len(s) <= 160 else s[:157] + "..."
    for r in got:
        print(f"{r['id']} [{r['class']}, rec {r['recurrences']}, {r['domain(s)']}] {cut(r['finding'])}"
              f"\n  fix: {cut(r['fix'])}\n  enforced-by: {cut(r['enforced-by'])}")
    print(f"{len(got)} rows")
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["--wall-clock"]:   # ledger.py --wall-clock [base] [branch]: the part's line
        # base origin/main when not given (retro 1b-3d-2, D1-59: its IndexError got the line typed)
        base = sys.argv[2] if len(sys.argv) > 2 else BASE
        if base.startswith("-"):   # a commit, never one of git's options (review)
            sys.exit(f"--wall-clock: {base!r} is not a base")
        sys.path.insert(0, str(ROOT))   # run as a script
        from scripts.push_checks import base_ref
        base_ref(base)   # local main refused (retro 1b-3d-2-mutants)
        branch = sys.argv[3] if len(sys.argv) > 3 else _git(ROOT, "rev-parse", "--abbrev-ref", "HEAD").strip()
        print(clock_line(base, branch))
        sys.exit(0)
    sys.exit(main())
