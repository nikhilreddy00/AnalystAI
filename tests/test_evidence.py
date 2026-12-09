"""The weakened-test report and the proof check (Part 6c-fixes-1b-v-1, scripts/evidence.py).

Every expected finding below is written out by hand from the plant, never read back from
`findings()` (1b-2: a Retry-After test compared against the same wrong number it checked)."""
import os
import subprocess
from pathlib import Path

import pytest

from scripts.push_checks import CI_STEPS

ROOT = Path(__file__).resolve().parents[1]
GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}

BASE_TEST = '''\
import pytest


def _check(rows):
    assert len(rows) == 3


@pytest.mark.parametrize("n", [1, 2])
def test_counts(n):
    assert n + n == 2 * n
    assert "too many" in str(ValueError("too many cells"))


def test_refused():
    with pytest.raises(ValueError, match="too many cells"):
        raise ValueError("too many cells")


def test_frame():
    assert sum([1, 2]) == pytest.approx(3.0)
    assert len("abc") == 3 and "a" in "abc"


def test_moves():
    assert 1 + 1 == 2
'''
FOLLOWS = "| branch | follows | kind |\n|---|---|---|\n"


class Repo:
    """A git repo in tmp_path: main (the base, origin/main) and a branch on top."""

    def __init__(self, path: Path):
        self.path = path
        self.git("init", "-q", "-b", "main")
        self.write("tests/test_a.py", BASE_TEST)
        self.write("docs/follows.md", FOLLOWS)
        self.write("app/core.py", "X = 1\n")
        self.commit("base")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.git("switch", "-q", "-c", "work")

    def git(self, *args: str) -> str:
        return subprocess.run(["git", *args], cwd=self.path, capture_output=True, text=True,
                              check=True, env={**os.environ, **GIT_ENV}).stdout

    def write(self, rel: str, text: str) -> None:
        (self.path / rel).parent.mkdir(parents=True, exist_ok=True)
        (self.path / rel).write_text(text)

    def edit(self, rel: str, old: str, new: str) -> None:
        text = (self.path / rel).read_text()
        assert text.count(old) == 1, old
        self.write(rel, text.replace(old, new))

    def commit(self, msg: str = "c") -> str:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", msg)
        return self.git("rev-parse", "HEAD").strip()

    def follows(self) -> None:
        self.write("docs/follows.md", FOLLOWS + "| work | — | feature |\n")


@pytest.fixture
def repo(tmp_path, monkeypatch):
    r = Repo(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GITHUB_EVENT_NAME", raising=False)
    return r


def _findings(repo: Repo) -> list[tuple[str, str]]:
    from scripts.evidence import findings
    head = repo.commit()
    return findings(repo.git("merge-base", head, "origin/main").strip(), head)


@pytest.mark.parametrize("old,new,want", [
    # weakenings, each by its own kind
    ('    assert len(rows) == 3\n', '    pass\n', [("tests/test_a.py::_check", "check removed")]),
    ('assert len(rows) == 3', 'assert len(rows) == 4',
     [("tests/test_a.py::_check", "expected value changed")]),
    ('assert len(rows) == 3', 'assert len(rows) >= 3', [("tests/test_a.py::_check", "check changed")]),
    ('match="too many cells"', 'match="too many"', [("tests/test_a.py::test_refused", "check changed")]),
    ('pytest.approx(3.0)', 'pytest.approx(3.0, abs=1)', [("tests/test_a.py::test_frame", "check changed")]),
    ('"n", [1, 2])', '"n", [1])', [("tests/test_a.py::test_counts", "decorator changed")]),
    ('def test_refused():\n', '@pytest.mark.skip\ndef test_refused():\n',
     [("tests/test_a.py::test_refused", "decorator changed")]),
    ('def test_frame():\n', 'def test_frame():\n    if True:\n        return\n',
     [("tests/test_a.py::test_frame", "early exit")]),
    ('def test_frame():\n', 'def test_frame():\n    pytest.importorskip("nothing")\n',
     [("tests/test_a.py::test_frame", "early exit")]),
    ('import pytest\n', 'import pytest\n\npytestmark = pytest.mark.skip\n',
     [("tests/test_a.py::<module>", "module skip")]),
    ('def test_moves', 'def test_moved', [("tests/test_a.py::test_moves", "deleted")]),
    ('assert len("abc") == 3 and "a" in "abc"', 'assert "a" in "abc"',
     [("tests/test_a.py::test_frame", "check removed")]),
    # free: an assert's message, a longer needle, a conjunct added, a new check
    ('assert len(rows) == 3', 'assert len(rows) == 3, rows', []),
    ('"too many" in', '"too many cells" in', []),
    ('assert len("abc") == 3 and "a" in "abc"', 'assert len("abc") == 3 and "a" in "abc" and "b" in "abc"', []),
    ('    assert 1 + 1 == 2\n', '    assert 1 + 1 == 2\n    assert 2 + 2 == 4\n', []),
])
def test_each_change_to_a_check_is_a_finding_unless_it_is_on_the_free_list(repo, old, new, want):
    repo.edit("tests/test_a.py", old, new)
    assert _findings(repo) == want


def test_a_moved_test_is_free_a_same_named_one_elsewhere_is_not(repo):
    repo.edit("tests/test_a.py", 'def test_moves():\n    assert 1 + 1 == 2\n', '')
    repo.write("tests/test_b.py", 'def test_moves():\n    assert 1 + 1 == 2\n')
    assert _findings(repo) == []
    repo.write("tests/test_b.py", 'def test_moves():\n    assert True\n')   # same name, weaker body
    assert _findings(repo) == [("tests/test_a.py::test_moves", "deleted")]


def test_a_renamed_file_is_still_compared_test_by_test(repo):
    repo.git("mv", "tests/test_a.py", "tests/test_c.py")
    repo.edit("tests/test_c.py", '    assert 1 + 1 == 2\n', '    pass\n')
    assert _findings(repo) == [("tests/test_c.py::test_moves", "check removed")]


def test_a_helper_or_fixture_change_is_a_finding(repo):
    repo.write("tests/conftest.py", "import pytest\n\n\n@pytest.fixture\ndef rows():\n    return [1, 2, 3]\n")
    repo.commit()
    repo.git("update-ref", "refs/remotes/origin/main", "HEAD")
    repo.edit("tests/conftest.py", "@pytest.fixture\n", '@pytest.fixture(scope="session")\n')
    assert _findings(repo) == [("tests/conftest.py::rows", "decorator changed")]


def test_pytest_options_and_deleted_test_files_are_findings(repo):
    repo.write("pyproject.toml", '[tool.pytest.ini_options]\naddopts = "-q"\n')
    repo.write("frontend/src/a.test.ts", "test('a', () => {})\n")
    repo.commit()
    repo.git("update-ref", "refs/remotes/origin/main", "HEAD")
    repo.write("pyproject.toml", '[tool.pytest.ini_options]\naddopts = "-q -m \'not slow\'"\n')
    (repo.path / "frontend/src/a.test.ts").unlink()
    assert _findings(repo) == [("frontend/src/a.test.ts", "file deleted"),
                               ("pyproject.toml::tool.pytest", "pytest options")]


# ---- the whole check: reasons, proof, follows ------------------------------------------------

def _check(repo: Repo, pull_request: bool = False) -> list[str]:
    from scripts.evidence import check
    return check(repo.commit(), pull_request)


def test_an_explained_weakening_passes_and_an_unexplained_one_prints_its_line(repo):
    repo.follows()
    repo.edit("tests/test_a.py", 'assert len(rows) == 3', 'assert len(rows) == 4')
    got = _check(repo)
    assert "- `tests/test_a.py::_check` (expected value changed): <why>" in got
    repo.write("docs/proof/p/README.md", "# p\n\n## Tests changed\n"
               "- `tests/test_a.py::_check` (expected value changed): the fixture gained a row\n")
    assert _check(repo) == []


def test_a_whole_file_reason_covers_its_kind_and_a_reason_with_no_finding_fails(repo):
    repo.follows()
    repo.edit("tests/test_a.py", 'assert len(rows) == 3', 'assert len(rows) == 4')
    repo.write("docs/proof/p/README.md", "## Tests changed\n"
               "- `tests/test_a.py::*` (expected value changed): every count grew by one\n")
    assert _check(repo) == []
    repo.write("docs/proof/p/README.md", "## Tests changed\n"
               "- `tests/test_a.py::*` (expected value changed): every count grew by one\n"
               "- `tests/test_a.py::test_frame` (check removed): stale\n")
    assert _check(repo) == ["reason with no finding: `tests/test_a.py::test_frame` (check removed)"]


def test_reasons_come_only_from_lines_the_branch_added(repo):
    """An old README's lines (a later branch edits it) explain nothing on this branch, and a
    reason outside `## Tests changed` is no reason."""
    repo.git("switch", "-q", "main")
    repo.write("docs/proof/old/README.md", "## Tests changed\n"
               "- `tests/test_a.py::_check` (expected value changed): old\n")
    repo.commit()
    repo.git("update-ref", "refs/remotes/origin/main", "HEAD")
    repo.git("switch", "-q", "work")
    repo.git("rebase", "-q", "main")
    repo.follows()
    repo.edit("tests/test_a.py", 'assert len(rows) == 3', 'assert len(rows) == 4')
    repo.write("docs/proof/old/README.md", "## Tests changed\n"
               "- `tests/test_a.py::_check` (expected value changed): old\n\n## Notes\n"
               "- `tests/test_a.py::_check` (expected value changed): not in the section\n")
    assert _check(repo) == ["- `tests/test_a.py::_check` (expected value changed): <why>"]


def test_product_code_needs_proof_that_links_a_file_and_is_newer_than_the_code(repo):
    repo.follows()
    repo.write("app/core.py", "X = 2\n")
    assert _check(repo)[0].startswith("no proof:")
    repo.write("docs/proof/p/README.md", "![shot](shot.png)\n")
    assert _check(repo) == ["broken link: docs/proof/p/README.md → shot.png"]
    repo.write("docs/proof/p/shot.png", "png")
    assert _check(repo) == []
    repo.write("app/core.py", "X = 3\n")   # the code moved after its proof
    assert _check(repo)[0].startswith("stale proof: docs/proof/p/README.md")
    repo.write("docs/proof/p/README.md", "![shot](shot.png) after X = 3\n")
    assert _check(repo) == []


def test_tests_docs_and_named_dotfiles_need_no_proof(repo):
    repo.follows()
    repo.write("docs/x.md", "x\n")
    repo.write(".gitleaksignore", "x\n")
    repo.write("frontend/e2e/a.spec.ts", "x\n")
    assert _check(repo) == []
    repo.write(".dockerignore", "x\n")   # changes the image: product
    assert _check(repo)[0].startswith("no proof:")


def test_every_branch_adds_a_follows_row(repo):
    repo.write("docs/x.md", "x\n")
    assert _check(repo) == ["no follows row: add `| <branch> | #<PR it follows> or — | "
                            "feature/fix/retro/proof/revert |` to docs/follows.md"]
    repo.follows()
    assert _check(repo) == []


def test_an_empty_range_outside_a_pull_request_passes(repo):
    from scripts.evidence import check
    head = repo.git("rev-parse", "HEAD").strip()
    assert check(head, False) == []


def test_an_empty_pull_request_range_is_refused(repo):
    from scripts.evidence import check
    head = repo.git("rev-parse", "HEAD").strip()
    assert check(head, True) == [f"empty range: {head[:7]} has nothing past origin/main"]
    repo.git("update-ref", "-d", "refs/remotes/origin/main")
    with pytest.raises(subprocess.CalledProcessError):
        check(head, True)


def test_main_behind_or_ahead_never_reads_as_a_deleted_test(repo):
    """Round 2 M2: main moving on after the branch forked is not this branch's change."""
    repo.follows()
    head = repo.commit()
    repo.git("switch", "-q", "main")
    repo.edit("tests/test_a.py", '    assert 1 + 1 == 2\n', '    pass\n')
    repo.commit()
    repo.git("update-ref", "refs/remotes/origin/main", "HEAD")
    repo.git("switch", "-q", "work")
    from scripts.evidence import check
    assert check(head, True) == []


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
    assert got[-2].startswith("no proof: product files changed (")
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
])
def test_the_ci_command_refuses_each_plant_by_its_kind(clone, plant, kind):
    assert CI_COMMAND in CI_STEPS, "the canary runs ci.yml's own step text"
    path, old, new = plant
    if old is None:
        clone.write(path, new)
    else:
        clone.edit(path, old, new)
    head = clone.commit("plant")
    env = {**os.environ, **GIT_ENV, "HEAD_SHA": head, "GITHUB_EVENT_NAME": "pull_request",
           "UV_PROJECT_ENVIRONMENT": str(ROOT / ".venv"), "UV_NO_SYNC": "1"}   # never touches .venv
    env.pop("VIRTUAL_ENV", None)
    out = subprocess.run(["bash", "-c", CI_COMMAND], cwd=clone.path, env=env, capture_output=True,
                         text=True, timeout=120)
    assert out.returncode == 1 and kind in out.stdout, out.stdout + out.stderr


def test_the_hook_runs_evidence_after_the_head_checks():
    hook = (ROOT / ".githooks/pre-push").read_text()
    step = CI_STEPS[CI_COMMAND]
    assert step == "uv run python scripts/push_checks.py evidence HEAD"
    at = hook.index(step)
    assert hook.index("uncommitted changes to tracked files") < at < hook.index("uv run ruff check .")
