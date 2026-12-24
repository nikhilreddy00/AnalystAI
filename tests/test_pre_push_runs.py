"""The pre-push hook, run (retro 1b-3d-2 post-green audit, P58-136 recurrence 5: its tests read
the hook as text, so `$importers` dropped from the long call, the readers `exit 1` dropped, a
`changed=` that diffs HEAD with itself and the fast call moved below the nightly all survived:
`"$importers" in hook` held on the assignment line alone). Here the hook runs in a temp repo
with every tool it calls stubbed: each stub logs its argv, and the calls are checked in order."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
GIT = ["git", "-c", "user.email=t@t", "-c", "user.name=t"]
FAST = ("uv run pytest -q -n 8 -rf tests/test_reader_guards.py tests/test_prose_audit.py "
        "tests/test_retro_ledger.py tests/test_steering_size.py "
        "tests/test_mutation_script.py::test_mutmuts_copy_is_every_tracked_file "
        "tests/test_wall_clock.py tests/test_plan_steps.py tests/test_one_definition.py "
        "tests/test_untrusted_data.py")
LONG = ("uv run pytest -q -n 8 -rf tests/test_touch.py tests/test_imp.py tests/test_read.py "
        "tests/test_second_pack.py tests/test_replay.py tests/test_suite_inputs_unchanged.py")
# uv's answers by a word of its argv: the hook reads these outputs
UV = """#!/bin/bash
echo "uv $*" >> "$LOG"
for w in "$@"; do [ "$w" = "${STUB_FAIL:-}" ] && exit 3; done
case " $* " in
  *" e2e "*|*" linux "*) echo no;;
  *" importers "*) echo tests/test_imp.py;;
  *" readers "*) echo tests/test_read.py;;
esac
exit 0
"""
LOGGER = '#!/bin/bash\necho "$(basename "$0") $*" >> "$LOG"\n' \
         'for w in "$@"; do [ "$w" = "${STUB_FAIL:-}" ] && exit 3; done\nexit ${STUB_EXIT:-0}\n'


def _repo(tmp_path: Path, conftest: bool) -> Path:
    origin, repo = tmp_path / "origin.git", tmp_path / "repo"
    subprocess.run([*GIT, "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    (repo / ".githooks").mkdir(parents=True)
    (repo / "frontend").mkdir()
    (repo / "tests").mkdir()
    shutil.copy(ROOT / ".githooks/pre-push", repo / ".githooks/pre-push")
    (repo / "README.md").write_text("x\n")
    run = lambda *a: subprocess.run([*GIT, "-C", str(repo), *a], check=True,  # noqa: E731
                                    capture_output=True)
    run("init", "-q", "-b", "main")
    run("add", ".")
    run("commit", "-qm", "base")
    run("remote", "add", "origin", str(origin))
    run("push", "-q", "origin", "main")
    run("checkout", "-qb", "work")
    (repo / "tests/test_touch.py").write_text("def test_x():\n    pass\n")
    if conftest:
        (repo / "tests/conftest.py").write_text("\n")
    run("add", ".")
    run("commit", "-qm", "work")
    return repo


def _push(tmp_path: Path, conftest: bool = False, **env) -> tuple[subprocess.CompletedProcess, list[str]]:
    repo = _repo(tmp_path, conftest)
    stubs, log = tmp_path / "stubs", tmp_path / "calls.log"
    stubs.mkdir()
    (stubs / "uv").write_text(UV)
    for name in ("uvx", "gh", "gitleaks", "npm", "npx", "node"):
        (stubs / name).write_text(LOGGER)
    for s in stubs.iterdir():
        s.chmod(0o755)
    head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True,
                          text=True, check=True).stdout.strip()
    got = subprocess.run(
        ["bash", ".githooks/pre-push", "origin", "x"], cwd=repo, capture_output=True, text=True,
        input=f"refs/heads/work {head} refs/heads/work {'0' * 40}\n", timeout=60,
        env={"PATH": f"{stubs}:/usr/bin:/bin:/usr/sbin", "HOME": str(tmp_path), "LOG": str(log),
             "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", **env})
    return got, log.read_text().splitlines() if log.exists() else []


def _at(calls: list[str], start: str) -> int:
    hits = [i for i, c in enumerate(calls) if c.startswith(start)]
    assert len(hits) == 1, (start, calls)
    return hits[0]


@pytest.mark.skipif(shutil.which("shasum") is None, reason="the hook's tree() needs shasum")
def test_the_hook_runs_its_checks_in_order_and_the_long_call_holds_every_pick(tmp_path):
    got, calls = _push(tmp_path)
    assert got.returncode == 0 and got.stdout.splitlines()[-1] == "pre-push: all checks passed", \
        (got.stdout, got.stderr)
    order = [_at(calls, s) for s in (
        "uv run python scripts/push_checks.py evidence HEAD", FAST, "gh run list",
        "uv run ruff check .", "uv run --no-project python scripts/push_checks.py pip-audit",
        "gitleaks git", "uv run python scripts/mutation.py --check",
        "uv run python scripts/diff_mutants.py", "uv run python scripts/"
        "push_checks.py detached", "uv run python scripts/push_checks.py readers", LONG,
        "uv run python scripts/push_checks.py linux")]
    assert order == sorted(order), calls   # the fast guards before the nightly and anything slow
    assert calls[_at(calls, "uv run pytest -q -n 8 -rf tests/test_touch.py")] == LONG
    base = subprocess.run([*GIT, "-C", str(tmp_path / "repo"), "rev-parse", "origin/main"],
                          capture_output=True, text=True, check=True).stdout.strip()
    for pick in ("push_checks.py readers", "mutation.py --check"):   # each diffs from the base
        assert calls[_at(calls, f"uv run python scripts/{pick}")].endswith(f" {base}"), calls
    assert calls[_at(calls, "uv run python scripts/diff_mutants.py")] == \
        f"uv run python scripts/diff_mutants.py {base} --check", calls
    assert "conftest changed" not in got.stdout
    assert "pre-push: 3 test files picked" in got.stdout


@pytest.mark.skipif(shutil.which("shasum") is None, reason="the hook's tree() needs shasum")
def test_a_conftest_change_is_said_before_the_long_call(tmp_path):
    got, _ = _push(tmp_path, conftest=True)
    assert got.returncode == 0, got.stdout
    out = got.stdout
    assert out.index("pre-push: conftest changed: every test") < out.index("test files picked")


@pytest.mark.skipif(shutil.which("shasum") is None, reason="the hook's tree() needs shasum")
@pytest.mark.parametrize("pick", ["readers", "importers"])
def test_a_failed_pick_stops_the_push_before_the_long_call(tmp_path, pick):
    got, calls = _push(tmp_path, STUB_FAIL=pick)
    assert got.returncode == 1 and f"push_checks.py {pick} failed" in got.stdout, got.stdout
    assert not [c for c in calls if c.startswith("uv run pytest -q -n 8 -rf tests/test_touch")]


@pytest.mark.skipif(shutil.which("shasum") is None, reason="the hook's tree() needs shasum")
def test_a_failed_check_stops_the_push_and_nothing_says_passed(tmp_path):
    got, calls = _push(tmp_path, STUB_FAIL="ruff")
    assert got.returncode == 3 and "all checks passed" not in got.stdout, got.stdout
    assert not [c for c in calls if c.startswith("uv run lint-imports")]


@pytest.mark.skipif(shutil.which("shasum") is None, reason="the hook's tree() needs shasum")
def test_a_red_mutant_check_stops_the_push(tmp_path):
    """PR #73's audit: nothing pinned the hook's stop on diff_mutants' --check."""
    got, calls = _push(tmp_path, STUB_FAIL="scripts/diff_mutants.py")
    assert got.returncode == 3 and "all checks passed" not in got.stdout, got.stdout
    assert not [c for c in calls if c.startswith("uv run python scripts/push_checks.py detached")]
