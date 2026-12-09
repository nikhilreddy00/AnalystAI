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
    assert sum([1, 2]) == pytest.approx(3.0, abs=0.01)
    assert len("abc") == 3 and "a" in "abc"


def test_moves():
    assert 1 + 1 == 2


def test_maybe():
    if not sum([1]):
        pytest.skip("empty")
    got = sum([1, 2])
    assert got > 1
    for x in [2, 3]:
        assert x > 1, "x"
        assert x < 9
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
    ('abs=0.01', 'abs=1', [("tests/test_a.py::test_frame", "check changed")]),   # a tolerance, never a value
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
    # review R7: the needle rule has a direction; `not in` asks for less with a longer needle
    ('"too many" in', '"too" in', [("tests/test_a.py::test_counts", "check changed")]),
    ('"too many" in', '"too many cells" not in', [("tests/test_a.py::test_counts", "check changed")]),
    ('abs=0.01', 'abs=0.01, rel=1', [("tests/test_a.py::test_frame", "check changed")]),
    ('assert len(rows) == 3', 'assert rows is None', [("tests/test_a.py::_check", "check changed")]),
    # review R2: a check neutered while its own text stays the same
    ('    assert len(rows) == 3\n', '    if False:\n        assert len(rows) == 3\n',
     [("tests/test_a.py::_check", "check changed")]),
    ('    assert len(rows) == 3\n', '    try:\n        assert len(rows) == 3\n    except AssertionError:\n        pass\n',
     [("tests/test_a.py::_check", "check changed")]),
    ('    assert 1 + 1 == 2\n', '    for _ in []:\n        assert 1 + 1 == 2\n',
     [("tests/test_a.py::test_moves", "check changed")]),
    ('assert len(rows) == 3', 'assert len(rows) is 3', [("tests/test_a.py::_check", "check changed")]),
    ('def test_moves():\n    assert 1 + 1 == 2\n', 'def test_moves():\n    return\n    assert 1 + 1 == 2\n',
     [("tests/test_a.py::test_moves", "early exit")]),
    # re-review: one rule, any other statement changed in an existing test is a finding
    ('    got = sum([1, 2])\n    assert got > 1\n', '    got = sum([1, 2])\n    return\n    assert got > 1\n',
     [("tests/test_a.py::test_maybe", "early exit")]),   # a second exit after one already there
    ('def test_moves():\n', 'def test_moves():\n    raise RuntimeError("skip")\n',
     [("tests/test_a.py::test_moves", "early exit")]),
    ('def test_moves():\n', 'def test_moves():\n    skip("x")\n', [("tests/test_a.py::test_moves", "early exit")]),
    ('got = sum([1, 2])', 'got = 3', [("tests/test_a.py::test_maybe", "body changed")]),   # Retry-After
    ('    assert 1 + 1 == 2\n', '    assert 1 + 1 == 2\n\n\ntest_moves = lambda: None\n',
     [("tests/test_a.py::<module>", "module changed")]),
    ('import pytest\n', 'import pytest\n\n__test__ = False\n', [("tests/test_a.py::<module>", "module skip")]),
    ('import pytest\n', 'import os\nimport pytest\n', []),   # an import is free
    ('assert x > 1, "x"', 'assert x > 1, f"{x} is small"', []),   # a message inside a loop: free
    ('        assert x < 9\n', '', [("tests/test_a.py::test_maybe", "check removed")]),   # one of a loop's checks
    ('for x in [2, 3]:', 'for x in [2]:', [("tests/test_a.py::test_maybe", "check changed")]),
    ('def test_moves():\n', 'def test_moves():\n    """Two."""\n', []),   # a docstring too
    # re-review 2: a free item must be inert
    ('def test_moves():\n', 'def test_moves():\n    with pytest.raises(ValueError):\n        pytest.skip("x")\n',
     [("tests/test_a.py::test_moves", "early exit")]),
    ('    got = sum([1, 2])\n', '    got = sum([1, 2])\n    assert (got := 3)\n',
     [("tests/test_a.py::test_maybe", "body changed")]),
    ('import pytest\n', 'import pytest\n\n\ndef len(x):\n    return 3\n', [("tests/test_a.py::<module>", "module changed")]),
    ('import pytest\n', 'import pytest\nfrom os import *\n', [("tests/test_a.py::<module>", "module changed")]),
    ('    assert 1 + 1 == 2\n', '    assert 1 + 1 == 2\n\n\nclass test_moves:\n    pass\n',
     [("tests/test_a.py::<module>", "module changed")]),
    ('    assert 1 + 1 == 2\n', '    assert 1 + 1 == 2\n\n\nfrom os import path as test_frame\n',
     [("tests/test_a.py::<module>", "module changed")]),
    # review R6: a parametrize case added asks for more
    ('"n", [1, 2])', '"n", [1, 2, 3])', []),
    ('"n", [1, 2])', '"n", [1, 3])', [("tests/test_a.py::test_counts", "decorator changed")]),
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


@pytest.mark.parametrize("to", ["tests/helpers_a.py", "tests/test_a.py.off", "archive/test_a.py"])
def test_a_test_file_moved_out_of_collection_is_deleted(repo, to):
    """Review R1: a rename that pytest stops collecting runs nothing, though every body is kept."""
    (repo.path / to).parent.mkdir(parents=True, exist_ok=True)
    repo.git("mv", "tests/test_a.py", to)
    assert _findings(repo) == [("tests/test_a.py", "file deleted")]


def test_a_test_moved_into_a_helper_or_an_uncollected_class_is_deleted(repo):
    repo.edit("tests/test_a.py", 'def test_moves():\n    assert 1 + 1 == 2\n', '')
    repo.write("tests/helpers.py", 'def test_moves():\n    assert 1 + 1 == 2\n')
    assert _findings(repo) == [("tests/test_a.py::test_moves", "deleted")]
    repo.write("tests/helpers.py", "")
    repo.write("tests/test_b.py", 'class Moves:\n    def test_moves(self):\n        assert 1 + 1 == 2\n')
    assert _findings(repo) == [("tests/test_a.py::test_moves", "deleted")]


def test_a_skip_on_a_class_or_in_collection_is_a_finding(repo):
    """Review R3: a class's decorators and body-level pytestmark; conftest's collect_ignore and
    pytest_* hooks (a new conftest too); pytest.ini, tox.ini and setup.cfg."""
    repo.write("tests/test_k.py", "class TestK:\n    def test_k(self):\n        assert 1\n")
    repo.commit()
    repo.git("update-ref", "refs/remotes/origin/main", "HEAD")
    repo.edit("tests/test_k.py", "class TestK:\n", "@pytest.mark.skip\nclass TestK:\n")
    assert _findings(repo) == [("tests/test_k.py::TestK", "decorator changed")]
    repo.edit("tests/test_k.py", "@pytest.mark.skip\nclass TestK:\n", "class TestK:\n    pytestmark = 1\n")
    assert _findings(repo) == [("tests/test_k.py::TestK", "decorator changed")]
    repo.edit("tests/test_k.py", "    pytestmark = 1\n", "")
    repo.write("tests/sub/conftest.py", 'collect_ignore = ["test_a.py"]\n')
    assert _findings(repo) == [("tests/sub/conftest.py::<module>", "module skip")]
    (repo.path / "tests/sub/conftest.py").unlink()
    repo.write("tests/conftest.py", "def pytest_collection_modifyitems(items):\n    items.clear()\n")
    assert _findings(repo) == [("tests/conftest.py::<module>", "module skip")]
    (repo.path / "tests/conftest.py").unlink()
    repo.write("tox.ini", "[pytest]\naddopts = -k nothing\n")
    assert _findings(repo) == [("tox.ini", "pytest options")]
    (repo.path / "tox.ini").unlink()
    # re-review: what runs before a test can skip it: autouse, setup_*, a class __init__
    for new in ("\n\n@pytest.fixture(autouse=True)\ndef _off():\n    pytest.skip('x')\n",
                "\n\ndef setup_module():\n    pytest.skip('x')\n"):
        repo.write("tests/test_a.py", BASE_TEST + new)
        assert _findings(repo) == [("tests/test_a.py::<module>", "module skip")]
    repo.write("tests/test_a.py", BASE_TEST)
    repo.edit("tests/test_k.py", "class TestK:\n", "class TestK:\n    def __init__(self):\n        pass\n\n")
    assert _findings(repo) == [("tests/test_k.py::<module>", "module skip")]
    repo.edit("tests/test_k.py", "    def __init__(self):\n        pass\n\n", "    def setUp(self):\n        pass\n\n")
    assert _findings(repo) == [("tests/test_k.py::<module>", "module skip")]   # unittest's spelling
    repo.edit("tests/test_k.py", "    def setUp(self):\n        pass\n\n", "")
    repo.edit("tests/test_k.py", "class TestK:\n", "class TestK(object):\n")
    assert _findings(repo) == [("tests/test_k.py::TestK", "decorator changed")]   # its bases decide collection
    repo.edit("tests/test_k.py", "class TestK(object):\n", "class TestK:\n")
    repo.write("tests/off.py", "import pytest\npytest.skip('x', allow_module_level=True)\n")
    assert _findings(repo) == [("tests/off.py::<module>", "module skip")]   # a new helper that skips importers


def test_binary_data_renamed_or_changed(repo):
    """Re-review: a renamed parquet crashed the check (read as text)."""
    repo.write("tests/fixtures/a.parquet", "")
    (repo.path / "tests/fixtures/a.parquet").write_bytes(b"PAR1\xff\xfe\x00" * 50)
    repo.commit()
    repo.git("update-ref", "refs/remotes/origin/main", "HEAD")
    repo.git("mv", "tests/fixtures/a.parquet", "tests/fixtures/b.parquet")
    assert _findings(repo) == []
    repo.git("mv", "tests/fixtures/b.parquet", "tests/fixtures/a.parquet")
    (repo.path / "tests/fixtures/a.parquet").write_bytes(b"PAR1\xff\xfe\x00" * 49 + b"PAR1\xff\xfe\x01")
    assert _findings(repo) == [("tests/fixtures/a.parquet", "expected value changed")]


def test_expected_data_a_test_reads_is_a_finding_when_it_changes(repo):
    """Review R4: the Retry-After class moved into data: a fixture or an eval case's answer."""
    repo.write("tests/fixtures/orders.csv", "id\n1\n")
    repo.write("evals/cases/q-1.yaml", "want: 3\n")
    repo.commit()
    repo.git("update-ref", "refs/remotes/origin/main", "HEAD")
    repo.write("tests/fixtures/orders.csv", "id\n1\n2\n")
    repo.write("evals/cases/q-1.yaml", "want: 4\n")
    repo.write("evals/cases/q-2.yaml", "want: 5\n")   # a new case asks for more: free
    assert _findings(repo) == [("evals/cases/q-1.yaml", "expected value changed"),
                               ("tests/fixtures/orders.csv", "expected value changed")]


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


def test_a_reason_covers_only_its_own_kind_and_file_and_never_the_placeholder(repo):
    """Review R8/R9: a reason with the right key but another kind, a wildcard on another file,
    and the pasted `<why>` explain nothing."""
    repo.follows()
    repo.edit("tests/test_a.py", 'assert len(rows) == 3', 'assert len(rows) == 4')
    unexplained = "- `tests/test_a.py::_check` (expected value changed): <why>"
    for line, extra in [
        ("- `tests/test_a.py::_check` (check changed): the count grew",
         "reason with no finding: `tests/test_a.py::_check` (check changed)"),
        ("- `tests/test_b.py::*` (expected value changed): the count grew",
         "reason with no finding: `tests/test_b.py::*` (expected value changed)"),
        ("- `tests/test_a.py::_check` (expected value changed): <why>",
         "reason not written: `tests/test_a.py::_check` (expected value changed) still says <why>"),
    ]:
        repo.write("docs/proof/p/README.md", f"## Tests changed\n{line}\n")
        assert _check(repo) == [unexplained, extra]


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


def test_proof_is_a_file_this_branch_added_never_the_readme_itself(repo):
    """Review R5: a README linking itself, or a typo fix in an old part's README whose links
    exist, is no proof of this branch's code."""
    repo.git("switch", "-q", "main")
    repo.write("docs/proof/old/README.md", "![old](old.png)\n")
    repo.write("docs/proof/old/old.png", "png")
    repo.commit()
    repo.git("update-ref", "refs/remotes/origin/main", "HEAD")
    repo.git("switch", "-q", "work")
    repo.git("rebase", "-q", "main")
    repo.follows()
    repo.write("app/core.py", "X = 2\n")
    repo.write("docs/proof/old/README.md", "![old](old.png) typo fixed\n")
    assert _check(repo)[0].startswith("no proof:")
    repo.write("docs/proof/p/README.md", "[me](README.md)\n")
    assert _check(repo)[0].startswith("no proof:")
    repo.write("docs/proof/p/README.md", "[me](README.md) ![shot](shot.png)\n")
    repo.write("docs/proof/p/shot.png", "png")
    assert _check(repo) == []


def test_code_and_its_proof_in_one_commit_pass(repo):
    repo.follows()
    repo.write("app/core.py", "X = 2\n")
    repo.write("docs/proof/p/README.md", "![shot](shot.png)\n")
    repo.write("docs/proof/p/shot.png", "png")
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


def test_a_follows_row_is_a_new_row_never_an_edited_one_or_the_header(repo):
    repo.write("docs/follows.md", FOLLOWS + "| old | — | feature |\n")
    repo.commit()
    repo.git("update-ref", "refs/remotes/origin/main", "HEAD")
    repo.write("docs/follows.md", FOLLOWS + "| old | — | fix |\n")
    assert _check(repo)[-1].startswith("no follows row:")
    repo.write("docs/follows.md", "| branch | follows | kind |\n|---|---|---|\n| old | — | feature |\n")
    repo.write("docs/x.md", "header rewritten only\n")
    repo.edit("docs/follows.md", "| branch | follows | kind |\n|---|---|---|\n",
              "| branch  | follows | kind |\n|----|---|---|\n")
    assert _check(repo)[-1].startswith("no follows row:")


def test_an_unparsable_test_file_stops_the_push_in_words(repo, capsys):
    from scripts.push_checks import main
    repo.follows()
    repo.edit("tests/test_a.py", "def test_moves():", "def test_moves(:")
    repo.commit()
    assert main(["evidence", "HEAD"]) == 2
    assert "evidence: tests/test_a.py at" in capsys.readouterr().out
    repo.git("update-ref", "-d", "refs/remotes/origin/main")
    assert main(["evidence", "HEAD"]) == 2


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
    if kind is None:
        assert out.returncode == 0 and out.stdout == "", out.stdout + out.stderr
    else:
        assert out.returncode == 1 and kind in out.stdout, out.stdout + out.stderr


def test_the_hook_runs_evidence_after_the_head_checks():
    hook = (ROOT / ".githooks/pre-push").read_text()
    step = CI_STEPS[CI_COMMAND]
    assert step == "uv run python scripts/push_checks.py evidence HEAD"
    at = hook.index(step)
    assert hook.index("uncommitted changes to tracked files") < at < hook.index("uv run ruff check .")
