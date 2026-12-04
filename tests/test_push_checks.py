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


def test_every_ci_check_runs_in_the_hook_or_says_why():
    """Retro 5.8c Part 6b (P58-33, third time): gitleaks ran only in CI, so a made-up key in a
    test failed CI after the push. Each CI step runs in the pre-push hook or says why it can't."""
    hook = (ROOT / ".githooks/pre-push").read_text()
    assert [t for t in _ci_steps() if ci_step(t) is None] == []
    assert [v for v in CI_STEPS.values() if not v.startswith("CI only: ") and v not in hook] == []
    assert ci_step("uv run pytest -q -n auto tests/test_deletion.py").endswith("tests/")
    assert ci_step("uv run semgrep --config p/python") is None   # a new CI check needs a line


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
