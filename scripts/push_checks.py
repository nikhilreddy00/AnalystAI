"""The pre-push hook's decisions, in one tested place (.githooks/pre-push calls these).

    uv run python scripts/push_checks.py e2e <base>       # exit 0: the push needs Playwright
    uv run python scripts/push_checks.py failed <dir>     # each report's failing cases, and how to read one

Retro 5.8c Part 6a: a push whose golden moved skipped Playwright (opt-in only) and CI found the
stale tiles; a red $0 eval said only "a suite failed" and its case took eight calls to find."""
import json
import re
import subprocess
import sys
from pathlib import Path

# a push of only these never changes what the browser shows: every other path runs Playwright
# (fail-safe: a new product folder runs it without anyone listing it)
NO_UI = ("docs/", "tests/", "evals/cases/", "evals/reports/", ".claude/", ".githooks/")


# Every CI step, by the start of its `run:` or `uses:` (the longest match wins): the text the
# pre-push hook runs it with, or why only CI runs it. Retro 5.8c Part 6b (P58-33, third time):
# gitleaks ran only in CI, so a made-up key in a test failed CI after the push. A CI step added
# without a line here fails tests/test_push_checks.py.
SETUP = "CI only: setup"
CI_STEPS = {
    "actions/checkout": SETUP, "astral-sh/setup-uv": SETUP, "actions/setup-node": SETUP,
    "odbcinst": SETUP, "uv sync": SETUP, "npm ci": SETUP, "npx playwright install": SETUP,
    "actions/upload-artifact": "CI only: the manual eval's report",
    "gitleaks/gitleaks-action": "gitleaks git",
    "uv export": "CI only: pip-audit's input",
    "uvx pip-audit": "CI only: report-only (continue-on-error) until the dependency upgrade PR",
    "uv run ruff check .": "uv run ruff check .",
    "uv run lint-imports": "uv run lint-imports",
    "uv run pytest -q -n auto": "uv run pytest -q -n 8",   # touched + gates; PREPUSH_FULL=1 all
    "uv run pytest -q -n auto tests/": "CI only: the stores on asyncpg need CI's Postgres service",
    "uv run python scripts/mutation.py --check": "uv run python scripts/mutation.py --check",
    "uv run python -m evals.run visualization": "for suite in visualization cleaning ingestion",
    "uv run python -m evals.run cleaning": "for suite in visualization cleaning ingestion",
    "uv run python -m evals.run ingestion": "for suite in visualization cleaning ingestion",
    "uv run python -m evals.run quality --checks-only": "evals.run quality --checks-only",
    'uv run python -m evals.run "$SUITE"': "CI only: the manual paid eval",
    "npx tsc --noEmit": "npx tsc --noEmit",
    "npm run lint": "npm run lint",
    "node --experimental-strip-types --test": "node --experimental-strip-types --test",
    "npx playwright test": "npx playwright test",
}


def gitleaks_pin(ci_yml: str) -> str:
    """The gitleaks version CI pins (one source: ci.yml's GITLEAKS_VERSION)."""
    m = re.search(r"GITLEAKS_VERSION:\s*([0-9.]+)", ci_yml)
    if not m:
        raise SystemExit("ci.yml pins no GITLEAKS_VERSION")
    return m[1]


def gitleaks_refusal(found: str, pin: str) -> str | None:
    """None when the local gitleaks is CI's; else why the push stops (PR #40 review: another
    version reads other rules, so a scan can pass here and fail in CI, P58-33's class)."""
    if found.strip().lstrip("v") == pin:
        return None
    return (f"pre-push: CI pins gitleaks {pin}, this machine has {found.strip() or 'none'}. "
            f"Install {pin}, or move GITLEAKS_VERSION in .github/workflows/ci.yml after a "
            "full-history scan with the new one (gitleaks git --redact .)")


def ci_step(text: str) -> str | None:
    """The CI_STEPS key a CI step's `run:`/`uses:` text starts with (the longest), or None."""
    keys = [k for k in CI_STEPS if text.startswith(k)]
    return max(keys, key=len) if keys else None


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
    cmd, arg = (*argv, "")[:2]
    if cmd == "gitleaks":   # push_checks.py gitleaks: exit 1 when the local version isn't CI's
        root = Path(__file__).resolve().parents[1]
        found = subprocess.run(["gitleaks", "version"], capture_output=True, text=True).stdout
        if why := gitleaks_refusal(found, gitleaks_pin(
                (root / ".github/workflows/ci.yml").read_text())):
            print(why)
            return 1
        return 0
    if cmd == "e2e":
        changed = subprocess.run(["git", "diff", "--name-only", arg, "HEAD"], capture_output=True,
                                 text=True, check=True).stdout.splitlines()
        return 0 if needs_e2e(changed) else 1
    print("\n".join(failed(Path(arg))) or "  (no report named a failing case)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
