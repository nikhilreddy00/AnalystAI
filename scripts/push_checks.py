"""The pre-push hook's decisions, in one tested place (.githooks/pre-push calls these).

    uv run python scripts/push_checks.py e2e <base>       # exit 0: the push needs Playwright
    uv run python scripts/push_checks.py failed <dir>     # each report's failing cases, and how to read one

Retro 5.8c Part 6a: a push whose golden moved skipped Playwright (opt-in only) and CI found the
stale tiles; a red $0 eval said only "a suite failed" and its case took eight calls to find."""
import json
import subprocess
import sys
from pathlib import Path

# a push of only these never changes what the browser shows: every other path runs Playwright
# (fail-safe: a new product folder runs it without anyone listing it)
NO_UI = ("docs/", "tests/", "evals/cases/", "evals/reports/", ".claude/", ".githooks/")


def needs_e2e(paths: list[str]) -> bool:
    """True when a changed file can move what the browser shows (product code, a pack, the
    golden, a fixture, the frontend): anything but docs, tests, eval cases/reports and markdown."""
    return any(not (p.startswith(NO_UI) or p.endswith(".md")) for p in paths if p)


def failed(directory: Path) -> list[str]:
    """One line per failing case of each report in `directory`, with the command that shows it."""
    out = []
    for path in sorted(directory.glob("*.json")):
        runs = json.loads(path.read_text()).get("runs", {})
        for cid, rs in runs.items():
            if not all(r.get("passed") for r in rs):
                out.append(f"  {cid}: uv run python -m evals.report {path} {cid}")
    return out


def main(argv: list[str]) -> int:
    cmd, arg = argv
    if cmd == "e2e":
        changed = subprocess.run(["git", "diff", "--name-only", arg, "HEAD"], capture_output=True,
                                 text=True, check=True).stdout.splitlines()
        return 0 if needs_e2e(changed) else 1
    print("\n".join(failed(Path(arg))) or "  (no report named a failing case)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
