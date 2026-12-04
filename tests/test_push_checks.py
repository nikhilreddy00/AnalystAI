"""The pre-push hook's decisions (scripts/push_checks.py) and that the hook calls them. Retro 5.8c
Part 6a: a golden re-pin pushed without Playwright (CI found stale tiles and a tile's wrong
currency note); a red $0 eval named no case."""
import json
from pathlib import Path

import pytest

import yaml

from scripts.push_checks import CI_STEPS, ci_step, failed, needs_e2e

ROOT = Path(__file__).resolve().parents[1]


def _ci_steps() -> list[str]:
    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    return [(s.get("uses") or "").split("@")[0] or s["run"].strip()
            for job in jobs.values() for s in job["steps"]]


def test_the_hooks_secret_scan_never_scans_nothing_and_runs_cis_version():
    """PR #40 review (P58-33's class again): the scan's range `$(git merge-base …)..HEAD` sat
    inside an argument, so a failed merge-base (no origin/main) became `..HEAD`: 0 commits
    scanned, "no leaks"; and any local gitleaks ran while CI pins one. The base is its own
    assignment (set -e stops there), the local version must be CI's pin (read from ci.yml),
    and a push of anything but the checked-out commit is refused (every check reads HEAD)."""
    from scripts.push_checks import gitleaks_pin, gitleaks_refusal
    hook = (ROOT / ".githooks/pre-push").read_text()
    code = [ln for ln in hook.splitlines() if not ln.lstrip().startswith("#")]
    assert 'base=$(git merge-base HEAD origin/main)' in code
    assert [ln for ln in code if "$(git merge-base" in ln and not ln.startswith("base=")] == []
    assert 'gitleaks git --log-opts="$base..HEAD"' in hook
    assert "scripts/push_checks.py gitleaks" in hook and "push the checked-out branch" in hook
    pin = gitleaks_pin((ROOT / ".github/workflows/ci.yml").read_text())
    assert pin == "8.30.1"
    assert gitleaks_refusal("8.30.1", pin) is None
    assert gitleaks_refusal("v8.30.1", pin) is None   # `gitleaks version` may print a v
    assert "CI pins gitleaks 8.30.1" in gitleaks_refusal("8.31.0", pin)


def test_every_ci_check_runs_in_the_hook_or_says_why():
    """Retro 5.8c Part 6b (P58-33, third time): gitleaks ran only in CI, so a made-up key in a
    test failed CI after the push. Each CI step runs in the pre-push hook or says why it can't."""
    hook = "\n".join(ln for ln in (ROOT / ".githooks/pre-push").read_text().splitlines()
                     if not ln.lstrip().startswith("#"))   # a comment runs nothing
    assert [t for t in _ci_steps() if ci_step(t) is None] == []
    assert [v for v in CI_STEPS.values() if not v.startswith("CI only: ") and v not in hook] == []
    assert ci_step("uv run semgrep --config p/python") is None   # a new CI check needs a line
    # exact, never a prefix (PR #40 review): a new step that starts like a known one is new
    assert ci_step("uv run pytest -q -n auto tests/test_new_gate.py") is None
    assert ci_step("uv sync --frozen && uv run new-check") is None
    assert ci_step("uv run pytest -q -n auto -m slow") is None


@pytest.mark.parametrize("paths,want", [
    (["evals/snapshots/golden.json"], True),          # the 6a miss: tiles moved, Playwright skipped
    (["agents/visualization_agent.py"], True),
    (["domain_packs/saas.yaml"], True),
    (["frontend/e2e/logistics_chat.spec.ts"], True),
    (["scripts/ui_check/make_fixture.py"], True),
    (["some_new_package/module.py"], True),           # fail-safe: an unlisted folder runs it
    (["docs/retro-ledger.md", "tests/test_saas.py", "evals/cases/quality/q-49.yaml", "README.md"], False),
    ([], False),
])
def test_a_push_runs_playwright_unless_it_changes_only_docs_tests_or_eval_cases(paths, want):
    assert needs_e2e(paths) is want


def test_a_red_eval_names_each_failing_case_and_the_command_that_shows_it(tmp_path):
    (tmp_path / "quality-1.json").write_text(json.dumps({"runs": {
        "q-49-saas": [{"passed": False}], "q-01-ok": [{"passed": True}]}}))
    assert failed(tmp_path) == [
        f"  q-49-saas: uv run python -m evals.report {tmp_path / 'quality-1.json'} q-49-saas"]


def test_the_hook_calls_both_decisions():
    hook = (ROOT / ".githooks" / "pre-push").read_text()
    assert "scripts/push_checks.py e2e" in hook and "scripts/push_checks.py failed" in hook
