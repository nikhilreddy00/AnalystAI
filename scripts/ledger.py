"""Query docs/retro-ledger.md: a session's Step 0 rows without reading the whole ledger
(retro 5.7b-3: ~75k characters read for one table's worth of rows).

    uv run python scripts/ledger.py --class C8                  # every C8 row
    uv run python scripts/ledger.py --min-recurrences 2 --files guardrails.py agents/insight_agent.py
    uv run python scripts/ledger.py --unenforced --wide          # whole cells, not cut

Filters combine (AND); --files keeps a row naming any file's path or basename (the branch's own:
--files $(git diff --name-only main...))."""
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


def wall_clock(times: list[str]) -> str:
    """A session note's `Wall clock:` line from its commits' ISO times (retro 1b-v-1: typed by hand,
    it said 13:30 for a last commit at 13:23)."""
    from datetime import datetime
    at = sorted(datetime.fromisoformat(t) for t in times)
    hours = (at[-1] - at[0]).total_seconds() / 3600
    return (f"Wall clock: {hours:.1f} h (first commit {at[0]:%Y-%m-%d %H:%M} → "
            f"last commit {at[-1]:%Y-%m-%d %H:%M})")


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
    if sys.argv[1:2] == ["--wall-clock"]:   # ledger.py --wall-clock <base>: base..HEAD's line
        import subprocess
        times = subprocess.run(["git", "log", "--format=%cI", f"{sys.argv[2]}..HEAD"], capture_output=True,
                               text=True, check=True).stdout.split()
        print(wall_clock(times) if times else f"no commits past {sys.argv[2]}")
        sys.exit(0)
    sys.exit(main())
