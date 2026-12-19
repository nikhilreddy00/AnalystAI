"""The evidence gate against this repo's own git: merged PRs it wasn't written from, and the
canary that runs ci.yml's exact command (Part 6c-fixes-1b-v-1). They read the repo's history and
clone it, so they sit in SOURCE_GUARDS (scripts/mutation.py): mutmut's copy is no git repo. The
cases that build their own repos stay in tests/test_evidence.py, which the mutation gate runs."""
import os
import subprocess

import pytest

from scripts.push_checks import CI_STEPS
from tests.test_evidence import BASE_TEST, FOLLOWS, GIT_ENV, ROOT, Repo


def test_merged_prs_the_rule_was_not_written_from_are_red(monkeypatch):
    """Plants from history (round-1 red team #9). PR #39 (a6dae7a) moved a count the Shopify
    import test expects, 12 → 16 orders: an expected value, said why. PR #46 changed product code
    and carried no proof on its branch (its proof came after the merge, in #47); and it is
    from before docs/follows.md. Reads git history: SOURCE_GUARDS in scripts/mutation.py."""
    from scripts.evidence import check, findings
    monkeypatch.chdir(ROOT)
    assert ("tests/test_imports.py::test_every_recorded_shopify_page_imports",
            "expected value changed") in findings("273e0c9", "7f20a5f")
    got = check("0d06e75", True, base="4c1c766")
    assert got[-3].startswith("no proof: product files changed (")
    # 1b-3c audit: #46 changed `_child` with no plant, which the plant guard now says
    assert got[-2].startswith("child code without a plant: connectors/csv_connector.py::_child ")
    assert got[-1].startswith("no follows row:")


# ---- the canary: CI's exact command, red on each plant by its kind ---------------------------

CI_COMMAND = 'uv run python scripts/push_checks.py evidence "$HEAD_SHA"'


@pytest.fixture
def clone(tmp_path):
    """The repo itself, cloned (objects shared), on a branch whose base is a planted test file:
    CI's command runs here exactly as written in ci.yml."""
    path = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", "--shared", "--no-checkout", str(ROOT), str(path)], check=True)
    r = Repo.__new__(Repo)
    r.path = path
    r.git("checkout", "-q", "--detach", subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT,
          capture_output=True, text=True, check=True).stdout.strip())
    for py in (ROOT / "scripts").glob("*.py"):   # this checkout's scripts, committed or not
        r.write(f"scripts/{py.name}", py.read_text())
    r.write("tests/test_canary_plant.py", BASE_TEST)
    r.write("docs/follows.md", FOLLOWS)
    r.commit("canary base")
    r.git("update-ref", "refs/remotes/origin/main", "HEAD")
    r.follows()
    return r


@pytest.mark.parametrize("plant,kind", [
    (("tests/test_canary_plant.py", '    assert len(rows) == 3\n', '    pass\n'), "(check removed)"),
    (("tests/test_canary_plant.py", 'def test_refused():\n', '@pytest.mark.skip\ndef test_refused():\n'),
     "(decorator changed)"),
    (("tests/test_canary_plant.py", 'match="too many cells"', 'match="too"'), "(check changed)"),
    (("app/planted_product.py", None, "X = 1\n"), "no proof:"),
    (None, None),   # the clean control: the follows row alone passes (a command that always fails can't)
])
def test_the_ci_command_refuses_each_plant_by_its_kind(clone, plant, kind):
    assert CI_COMMAND in CI_STEPS, "the canary runs ci.yml's own step text"
    path, old, new = plant or (None, None, None)
    if path and old is None:
        clone.write(path, new)
    elif path:
        clone.edit(path, old, new)
    head = clone.commit("plant")
    env = {**os.environ, **GIT_ENV, "HEAD_SHA": head, "GITHUB_EVENT_NAME": "pull_request",
           "UV_PROJECT_ENVIRONMENT": str(ROOT / ".venv"), "UV_NO_SYNC": "1"}   # never touches .venv
    env.pop("VIRTUAL_ENV", None)
    out = subprocess.run(["bash", "-c", CI_COMMAND], cwd=clone.path, env=env, capture_output=True,
                         text=True, timeout=120)
    _summary(path, kind, out)
    if kind is None:
        assert out.returncode == 0 and out.stdout == "", out.stdout + out.stderr
    else:
        assert out.returncode == 1 and kind in out.stdout, out.stdout + out.stderr


def _summary(path: str | None, kind: str | None, out: subprocess.CompletedProcess) -> None:
    """Retro 1b-v-1: CI's `pytest -q` shows no test's output, so the PR's proof couldn't quote the
    canary. On GitHub Actions each plant's result goes to the run's summary page."""
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        said = next((ln for ln in out.stdout.splitlines() if ln.startswith(("- `", "no "))), "(nothing)")
        with open(summary, "a") as f:
            f.write(f"- canary `{path or 'clean control'}` → exit {out.returncode}, "
                    f"expected {kind or 'exit 0'}: {said}\n")


def test_the_canary_writes_each_result_to_the_ci_summary(tmp_path, monkeypatch):
    page = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(page))
    _summary("tests/x.py", "(check removed)", subprocess.CompletedProcess(
        [], 1, "evidence: explain …\n- `tests/x.py::test_a` (check removed): <why>\n", ""))
    _summary(None, None, subprocess.CompletedProcess([], 0, "", ""))
    assert page.read_text() == (
        "- canary `tests/x.py` → exit 1, expected (check removed): - `tests/x.py::test_a` (check removed): <why>\n"
        "- canary `clean control` → exit 0, expected exit 0: (nothing)\n")


def test_the_hook_runs_evidence_after_the_head_checks():
    hook = (ROOT / ".githooks/pre-push").read_text()
    step = CI_STEPS[CI_COMMAND]
    assert step == "uv run python scripts/push_checks.py evidence HEAD"
    at = hook.index(step)
    assert hook.index("uncommitted changes to tracked files") < at < hook.index("uv run ruff check .")
