"""The weakened-test report and the proof check (Part 6c-fixes-1b-v-1, scripts/evidence.py).

Every expected finding below is written out by hand from the plant, never read back from
`findings()` (1b-2: a Retry-After test compared against the same wrong number it checked)."""
import os
import subprocess
from pathlib import Path

import pytest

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


# ---- Part 6c-fixes-1b-v-m: each test kills a family of the gate's own mutation survivors --------
# Expected values are worked out by hand from the rule in evidence.py's docstring, never read back.

def _based(repo: Repo, files: dict[str, str]) -> None:
    """Commit `files` on the branch and make that commit the base (origin/main)."""
    for rel, text in files.items():
        repo.write(rel, text)
    repo.commit("base")
    repo.git("update-ref", "refs/remotes/origin/main", "HEAD")


def _long(n: int, line: str) -> str:
    return "".join(f"    {line}\n" for _ in range(n))


VALUES = f'''\
def test_value():
    assert len(rows) == [rows, 2]


def test_call():
    assert f(1) == g(2)


def test_kw():
    assert f(1) == g(a=1)


def test_attr():
    assert f(1) == x.a


def test_list():
    assert f(1) == [x, 1]


def test_type():
    assert f(1) == [x]


def test_and():
    assert f(1) == 1 and g(2) == 2


def test_and3():
    assert x and f(7) == 7 and g(8) == 8


def test_dict():
    assert d == {{**base, "k": 1}}


def test_loop():
    for x in y:
        assert x
        with open(x):
            pass


def test_open():
    x = 1
    with open(x):
        pass


def test_long():
{_long(105, "assert f()")}    assert x == 1
{_long(105, "assert f()")}

def test_long_and():
    assert {" and ".join(["y"] * 105)} and x == 1 and {" and ".join(["y"] * 105)}
'''


@pytest.mark.parametrize("old,new,want", [
    ("[rows, 2]", "[rows, 3]", [("test_value", "expected value changed")]),
    ("== g(2)", "== h(2)", [("test_call", "check changed")]),   # a name is no value
    ("g(a=1)", "g(a=2)", [("test_kw", "check changed")]),   # a keyword is a tolerance or a pattern
    ("x.a", "x.b", [("test_attr", "check changed")]),
    ("[x, 1]", "[x, 1, 2]", [("test_list", "check changed")]),
    ("== [x]", "== 3", [("test_type", "check changed")]),   # an expression became a literal
    ("g(2) == 2", "g(2) == 3", [("test_and", "expected value changed")]),   # one operand of an `and`
    ("assert f(1) == 1 and g(2) == 2", "assert f(1) == 2",   # one operand changed, one gone:
     [("test_and", "check removed")]),                        # the more severe kind, not the later name
    ("assert x and f(7) == 7 and g(8) == 8", "assert x and f(7) == 3 and g(8) == 5",   # two operands
     [("test_and3", "expected value changed")]),                                      # past the first
    ('"k": 1', '"k": 2', [("test_dict", "expected value changed")]),   # a `**` key is None, not a node
    # a with-open is no check: the loop keeps its one assert, so "check changed", never "removed"
    ("        with open(x):\n            pass\n", "", [("test_loop", "check changed")]),
    ("    with open(x):\n        pass\n", "", [("test_open", "body changed")]),
    ("assert x == 1", "assert x == 2", [("test_long", "expected value changed")]),   # 211 statements
    ("and x == 1 and", "and x == 2 and", [("test_long_and", "expected value changed")]),   # 211 operands
])
def test_an_expected_value_is_told_from_a_changed_check(repo, old, new, want):
    _based(repo, {"tests/test_v.py": VALUES})
    repo.edit("tests/test_v.py", old, new)
    assert _findings(repo) == [(f"tests/test_v.py::{name}", kind) for name, kind in want]


@pytest.mark.parametrize("old,new,want", [
    ('    assert got > 1\n', '', [("test_maybe", "check removed")]),
    ('    got = sum([1, 2])\n', '', [("test_maybe", "body changed")]),
    ('got = sum([1, 2])', 'got = sum([1, 2]) or pytest.skip("x")', [("test_maybe", "early exit")]),
    ('    got = sum([1, 2])\n    assert got > 1\n',   # two statements replaced by three
     '    got = sum([1, 2, 3])\n    assert got > 2\n    x = 1\n',
     [("test_maybe", "body changed"), ("test_maybe", "check changed")]),
    ('    got = sum([1, 2])\n    assert got > 1\n    for x in [2, 3]:\n        assert x > 1, "x"\n'
     '        assert x < 9\n', '    pass\n',   # three replaced by one
     [("test_maybe", "body changed"), ("test_maybe", "check removed")]),
    ('    assert len(rows) == 3\n', '    assert len(rows) == 3 and rows\n', []),   # one operand added
    ('    with pytest.raises(ValueError, match="too many cells"):\n        raise ValueError("too many cells")\n',
     '    if True:\n        pass\n', [("test_refused", "check removed")]),   # a raises block gone
    # every name in EXITS (a module constant: mutmut never mutates one; blind plant 03 found xfail unpinned)
    ('def test_moves():\n', 'def test_moves():\n    pytest.xfail("x")\n', [("test_moves", "early exit")]),
    ('def test_moves():\n', 'def test_moves():\n    pytest.exit("x")\n', [("test_moves", "early exit")]),
])
def test_each_statement_change_by_kind(repo, old, new, want):
    repo.edit("tests/test_a.py", old, new)
    assert _findings(repo) == [(f"tests/test_a.py::{name}", kind) for name, kind in want]


@pytest.mark.parametrize("block,want", [
    ('    with pytest.warns(UserWarning):\n        warnings.warn("x")\n', []),   # a new check
    ('    with open("f"):\n        pass\n', ["body changed"]),
    ('    with ctx.lock:\n        pass\n', ["body changed"]),
    ('    with pytest.deprecated_call():\n        pass\n', ["body changed"]),   # pytest, not a check
    ('    with foo.raises(ValueError):\n        int("x")\n', ["body changed"]),   # raises, not pytest's
    ('    with raises(ValueError):\n        int("x")\n', ["body changed"]),
])
def test_only_a_pytest_raises_or_warns_block_is_a_new_check(repo, block, want):
    repo.edit("tests/test_a.py", "    assert 1 + 1 == 2\n", "    assert 1 + 1 == 2\n" + block)
    assert _findings(repo) == [("tests/test_a.py::test_moves", k) for k in want]


MODULE = '''\
"""Module doc."""
import pytest
from h import helper

LIMIT = 3
assert_ok = make_checker(strict=True)
checker: Checker = make_checker(strict=True)


def json():
    return {}


def own():
    return 3


def setup_module():
    pass


class TestK:
    """Class doc."""

    def test_k(self):
        """Fn doc."""
        assert LIMIT == 3


@pytest.mark.parametrize("n", [1, 2], ids=["a", "b"])
def test_p(n):
    assert n
'''
MODULE_CHANGED = [("tests/test_m.py::<module>", "module changed")]


@pytest.mark.parametrize("old,new,want", [
    ("assert LIMIT == 3", 'assert LIMIT == 3, "m"', []),   # the module's own lines stay as they were
    ("LIMIT = 3\n", "", MODULE_CHANGED),   # a constant only removed
    ('"""Module doc."""', '"""Module doc, longer."""', []),
    ('"""Class doc."""', '"""Class doc, longer."""', []),
    ('"""Fn doc."""', '"""Fn doc, longer."""', []),
    ("    assert n\n", "    assert n\n\n\ndef teardown_module():\n    pass\n", [("tests/test_m.py::<module>", "module skip")]),
    ("        assert LIMIT == 3\n", "        assert LIMIT == 3\n\n    def __new__(cls):\n        return object.__new__(cls)\n",
     [("tests/test_m.py::<module>", "module skip")]),
    ("    assert n\n", "    assert n\n\n\ndef assert_ok(x):\n    pass\n", MODULE_CHANGED),   # rebinds a value
    ("    assert n\n", "    assert n\n\n\ndef checker(x):\n    pass\n", MODULE_CHANGED),   # an annotated one
    ("import pytest\n", "import pytest\nimport json.decoder\n", MODULE_CHANGED),   # binds `json`
    # a case added, but its `ids=` keyword changed too: any keyword change is a finding (a keyword
    # can change what runs: the free rule reads only the case list)
    ('[1, 2], ids=["a", "b"]', '[1, 2, 3], ids=["a", "b", "c"]', [("tests/test_m.py::test_p", "decorator changed")]),
    ('[1, 2], ids=["a", "b"]', '[1, 2, 3], ids=["a", "b"]', []),
    pytest.param("from h import helper\n", "\n\ndef helper():\n    return 3\n", MODULE_CHANGED, id="import-to-def"),
    ("from h import helper\n", "\n\nclass helper:\n    pass\n", MODULE_CHANGED),
    # a helper's def replaced by two imports of its name: bound more times than before
    ("def own():\n    return 3\n", "from a import own\nfrom b import own\n",
     [("tests/test_m.py::<module>", "module changed"), ("tests/test_m.py::own", "deleted")]),
])
def test_the_module_level_of_a_test_file(repo, old, new, want):
    _based(repo, {"tests/test_m.py": MODULE})
    repo.edit("tests/test_m.py", old, new)
    assert _findings(repo) == want


def test_a_helper_moved_to_a_helpers_file_and_imported_stays_free(repo):
    _based(repo, {"tests/test_m.py": MODULE})
    repo.edit("tests/test_m.py", "def own():\n    return 3\n", "from tests.helpers import own\n")
    repo.write("tests/helpers.py", "def own():\n    return 3\n")
    assert _findings(repo) == []


def test_a_name_bound_by_an_import_and_a_def_already_is_no_new_fake(repo):
    _based(repo, {"tests/test_x.py": "from h import x\n\n\ndef x():\n    return 1\n\n\ndef test_t():\n    assert x()\n"})
    repo.edit("tests/test_x.py", "    assert x()\n", '    assert x(), "m"\n')
    assert _findings(repo) == []


PYTEST_OPTS ='[project]\nname = "x"\n\n[tool.pytest.ini_options]\naddopts = "-q"\n'


def test_pytest_options_are_read_only_from_the_pytest_table(repo):
    repo.write("pyproject.toml", '[project]\nname = "x"\n')   # added with no tool table at all
    assert _findings(repo) == []
    repo.write("pyproject.toml", "[tool.ruff]\nline-length = 99\n")   # a tool table, no pytest one
    assert _findings(repo) == []
    repo.write("pyproject.toml", "[tool.ruff]\nline-length = 99\n\n[tool.pytest]\n")   # an empty one: no options
    assert _findings(repo) == []
    _based(repo, {"pyproject.toml": PYTEST_OPTS})
    repo.write("pyproject.toml", PYTEST_OPTS.replace('"x"', '"y"'))   # the options stay as they were
    assert _findings(repo) == []
    repo.write("pyproject.toml", "[project\n")
    head = repo.commit()
    from scripts.evidence import Unreadable, findings
    with pytest.raises(Unreadable) as e:
        findings(repo.git("merge-base", head, "origin/main").strip(), head)
    assert str(e.value).startswith(f"pyproject.toml at {head[:7]} can't be parsed: ")


@pytest.mark.parametrize("how", ["delete", "rename"])
def test_pyproject_deleted_or_renamed_away_drops_its_pytest_options(repo, how):
    _based(repo, {"pyproject.toml": PYTEST_OPTS})
    if how == "delete":
        (repo.path / "pyproject.toml").unlink()
    else:
        repo.git("mv", "pyproject.toml", "old.toml")
    assert _findings(repo) == [("pyproject.toml::tool.pytest", "pytest options")]


def test_expected_data_moved_out_of_reach_is_deleted(repo):
    """Silent-failure review: a golden file renamed out of tests/, or into a .py, ran nothing."""
    _based(repo, {"tests/golden/case1.json": '{"n": 1}\n', "tests/golden/case2.json": '{"n": 2}\n',
                  "evals/cases/x.py": "WANT = 3\n"})
    repo.git("mv", "tests/golden/case1.json", "docs/case1.json")
    repo.git("mv", "tests/golden/case2.json", "tests/golden/case2.py")
    repo.write("evals/cases/x.py", "WANT = 4\n")   # a case's .py is expected data too
    assert _findings(repo) == [("evals/cases/x.py", "expected value changed"),
                               ("tests/golden/case1.json", "file deleted"),
                               ("tests/golden/case2.json", "file deleted")]


def test_a_file_git_reads_as_no_utf8_stops_in_words(repo):
    repo.write("pyproject.toml", "")
    (repo.path / "pyproject.toml").write_bytes(b'[project]\nname = "\xff"\n')
    head = repo.commit()
    from scripts.evidence import Unreadable, findings
    with pytest.raises(Unreadable) as e:
        findings(repo.git("merge-base", head, "origin/main").strip(), head)
    assert str(e.value).startswith(f"git show {head}:pyproject.toml: not UTF-8")


def test_every_finding_of_one_branch_is_kept(repo):
    """A deleted test file, an edited test and a new helper that skips, in one branch."""
    _based(repo, {"tests/test_0.py": "def test_0():\n    assert 1\n", "pytest.ini": "[pytest]\n"})
    (repo.path / "tests/test_0.py").unlink()
    repo.edit("tests/test_a.py", "    assert 1 + 1 == 2\n", "    pass\n")
    repo.write("tests/zz_helper.py", 'import pytest\npytest.skip("x", allow_module_level=True)\n')
    repo.git("mv", "pytest.ini", "docs/old.ini")   # pytest stops reading it
    assert _findings(repo) == [("docs/old.ini", "pytest options"), ("tests/test_0.py", "file deleted"),
                               ("tests/test_a.py::test_moves", "check removed"),
                               ("tests/zz_helper.py::<module>", "module skip")]


def test_a_class_test_moved_to_a_module_level_test_elsewhere_is_free(repo):
    _based(repo, {"tests/test_c.py": "class TestA:\n    def test_x(self):\n        assert 1\n\n\n"
                                     "def test_y():\n    assert 2\n"})
    repo.edit("tests/test_c.py", "class TestA:\n    def test_x(self):\n        assert 1\n\n\n", "")
    repo.write("tests/test_d.py", "def test_x():\n    assert 1\n")
    assert _findings(repo) == []


def test_a_deleted_helper_file_is_a_finding_a_deleted_product_file_is_not(repo):
    _based(repo, {"tests/helpers.py": "def rows():\n    return [1]\n"})
    (repo.path / "tests/helpers.py").unlink()
    assert _findings(repo) == [("tests/helpers.py", "file deleted")]
    repo.write("tests/helpers.py", "def rows():\n    return [1]\n")
    repo.follows()
    (repo.path / "app/core.py").unlink()   # needs `--`: the path is gone from the work tree
    repo.write("docs/proof/p/README.md", "![shot](shot.png)\n")
    repo.write("docs/proof/p/shot.png", "png")
    assert _check(repo) == []


def test_renames_are_paired_whatever_git_is_configured_to_do(repo):
    """A rename between two modified files, with diff.renames off in the repo's config."""
    body = "".join(f"def test_{i}():\n    assert {i}\n\n\n" for i in range(8))
    _based(repo, {"tests/test_m.py": body, "tests/test_z.py": "def test_z():\n    assert 1\n"})
    repo.git("config", "diff.renames", "false")
    repo.edit("tests/test_a.py", "    assert 1 + 1 == 2\n", "    pass\n")
    repo.git("mv", "tests/test_m.py", "tests/test_n.py")
    repo.edit("tests/test_n.py", "    assert 3\n", "    pass\n")
    repo.edit("tests/test_z.py", "    assert 1\n", "    pass\n")
    assert _findings(repo) == [("tests/test_a.py::test_moves", "check removed"),
                               ("tests/test_n.py::test_3", "check removed"),
                               ("tests/test_z.py::test_z", "check removed")]


def test_the_check_reads_commits_never_the_work_tree(repo):
    """Run with main checked out: the branch's README and code exist only in its commits."""
    from scripts.evidence import check
    repo.follows()
    repo.write("app/core.py", "X = 2\n")
    repo.commit()
    repo.write("docs/proof/p/README.md", "![shot](shot.png)\n")
    repo.write("docs/proof/p/shot.png", "png")
    fresh = repo.commit()
    repo.write("app/core.py", "X = 3\n")
    stale = repo.commit()
    repo.git("switch", "-q", "main")
    assert check(fresh, False) == []
    assert check(stale, False) == [f"stale proof: docs/proof/p/README.md last changed before the product "
                                   f"change {stale[:7]}"]


def test_origin_main_is_found_in_packed_refs(repo):
    repo.follows()
    head = repo.commit()
    repo.git("pack-refs", "--all")
    from scripts.evidence import check
    assert check(head, False) == []


def test_no_proof_names_the_first_three_product_files(repo):
    repo.follows()
    repo.edit("tests/test_a.py", "assert len(rows) == 3", "assert len(rows) == 4")
    for name in ("a", "b", "c"):
        repo.write(f"app/{name}.py", "X = 1\n")
    repo.write("app/core.py", "X = 2\n")
    assert _check(repo) == ["- `tests/test_a.py::_check` (expected value changed): <why>",
                            "no proof: product files changed (app/a.py, app/b.py, app/c.py …) and no "
                            "docs/proof/<part>/README.md changed here links a file this branch added to its folder"]


def test_proof_links_with_an_anchor_or_a_scheme_and_a_broken_one_said_quietly(repo, capfd):
    repo.follows()
    repo.write("app/core.py", "X = 2\n")
    repo.write("docs/proof/p/README.md", "[pr](https://example.com/a) ![shot](shot.png#top)\n")
    repo.write("docs/proof/p/shot.png", "png")
    assert _check(repo) == []
    repo.write("docs/proof/p/README.md", "![gone](gone.png)\n")
    capfd.readouterr()
    assert _check(repo) == ["broken link: docs/proof/p/README.md → gone.png"]
    assert capfd.readouterr().err == ""   # git's own complaint never reaches the reader


def test_an_unparsable_test_file_says_its_commit(repo):
    repo.edit("tests/test_a.py", "def test_moves():", "def test_moves(:")
    head = repo.commit()
    from scripts.evidence import Unreadable, findings
    with pytest.raises(Unreadable) as e:
        findings(repo.git("merge-base", head, "origin/main").strip(), head)
    assert str(e.value).startswith(f"tests/test_a.py at {head[:7]} can't be parsed: ")


def test_an_old_files_invalid_escape_reads_even_when_warnings_are_errors(repo):
    import warnings
    _based(repo, {"tests/test_w.py": 'def test_w():\n    assert "\\d"\n'})
    repo.edit("tests/test_w.py", '    assert "\\d"\n', '    assert "\\d"\n    assert 1\n')
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert _findings(repo) == []


@pytest.mark.parametrize("readme,want", [
    # a reason above any `## ` heading is in no section
    ("- `tests/test_a.py::_check` (expected value changed): grew\n## Tests changed\n",
     ["- `tests/test_a.py::_check` (expected value changed): <why>"]),
    # appended to an old README's section: explains
    ("## Tests changed\n- `old` (deleted): old\n- `tests/test_a.py::_check` (expected value changed): grew\n", []),
    # one line inserted above an old reason: the old reason, now on line 3, still explains nothing
    ("## Tests changed\nnew words\n- `tests/test_a.py::_check` (expected value changed): old\n",
     ["- `tests/test_a.py::_check` (expected value changed): <why>"]),
])
def test_reasons_are_read_from_the_lines_this_branch_added_to_the_section(repo, readme, want):
    _based(repo, {"docs/proof/old/README.md": "## Tests changed\n"
                  "- `tests/test_a.py::_check` (expected value changed): old\n"
                  if "new words" in readme else "## Tests changed\n- `old` (deleted): old\n"})
    repo.follows()   # adds line 3 of docs/follows.md: the same number as the old reason
    repo.edit("tests/test_a.py", "assert len(rows) == 3", "assert len(rows) == 4")
    repo.write("docs/proof/old/README.md", readme)
    assert _check(repo) == want


NO_ROW = ["no follows row: add `| <branch> | #<PR it follows> or — | feature/fix/retro/proof/revert |` to docs/follows.md"]


@pytest.mark.parametrize("base_rows,rows,want", [
    ("| old | — | feature |\n", "| old | — | fix |\n| work | — | feature |\n", []),   # same follows cell
    ("| a (#1) | — | feature |\n", "| a (#2) | — | feature |\n", []),
    ("|1|a|\n", "|X1|b|\n", []),
    pytest.param("| old | — | feature |\n", "| old | — | feature |\n| | #12 | fix |\n", NO_ROW, id="empty-first-cell"),
])
def test_a_follows_row_is_found_by_its_first_cell(repo, base_rows, rows, want):
    _based(repo, {"docs/follows.md": FOLLOWS + base_rows})
    repo.write("docs/follows.md", FOLLOWS + rows)
    assert _check(repo) == want


def test_a_table_elsewhere_or_a_header_alone_is_no_follows_row(repo):
    from scripts.evidence import check
    repo.write("docs/x.md", "| a | b |\n|---|---|\n| 1 | 2 |\n")
    assert _check(repo) == NO_ROW
    repo.git("switch", "-q", "main")
    (repo.path / "docs/follows.md").unlink()
    repo.commit("no follows file")
    repo.git("update-ref", "refs/remotes/origin/main", "HEAD")
    repo.git("switch", "-q", "work")
    repo.git("rebase", "-q", "main")
    repo.write("docs/follows.md", FOLLOWS)   # created fresh: the header and its rule only
    head = repo.commit()
    repo.git("switch", "-q", "main")   # no docs/follows.md in the work tree
    assert check(head, False) == NO_ROW


def test_every_skip_name_and_ini_file_is_read(repo):
    """SKIP_NAMES and INI are module constants (mutmut never mutates one): each member pinned."""
    repo.write("tests/conftest.py", 'collect_ignore_glob = ["test_a*"]\n')
    assert _findings(repo) == [("tests/conftest.py::<module>", "module skip")]
    (repo.path / "tests/conftest.py").unlink()
    repo.write("setup.cfg", "[tool:pytest]\naddopts = -k nothing\n")
    assert _findings(repo) == [("setup.cfg", "pytest options")]


def test_a_deleted_proof_readme_is_no_proof_and_no_crash(repo):
    _based(repo, {"docs/proof/old/README.md": "![old](old.png)\n", "docs/proof/old/old.png": "png"})
    repo.follows()
    (repo.path / "docs/proof/old/README.md").unlink()
    assert _check(repo) == []


def test_norm_leaves_the_statement_it_reads_unchanged():
    import ast
    from scripts.evidence import _norm
    stmt = ast.parse("for x in y:\n    assert x, 'm'\n").body[0]
    before = ast.dump(stmt)
    _norm(stmt)
    assert ast.dump(stmt) == before


def test_a_test_or_its_data_replaced_by_a_symlink_is_a_finding(repo):
    _based(repo, {"tests/fixtures/data.json": '{"n": 1}\n', "tests/fixtures/other.json": '{"n": 2}\n',
                  "tests/test_s.py": "def test_s():\n    assert 1\n"})
    (repo.path / "tests/fixtures/data.json").unlink()
    (repo.path / "tests/fixtures/data.json").symlink_to("other.json")
    (repo.path / "tests/test_s.py").unlink()
    (repo.path / "tests/test_s.py").symlink_to("test_a.py")
    assert _findings(repo) == [("tests/fixtures/data.json", "expected value changed"),
                               ("tests/test_s.py::<module>", "module changed"),
                               ("tests/test_s.py::test_s", "deleted")]


def test_a_status_letter_outside_the_known_ones_is_unreadable(monkeypatch):
    import scripts.evidence as ev
    monkeypatch.setattr(ev, "git", lambda *a: "M\0tests/m.py\0C075\0tests/a.py\0tests/b.py\0")
    with pytest.raises(ev.Unreadable) as e:
        ev.changes("base", "head")
    assert str(e.value) == "git diff says C075 for tests/a.py: not a status this check reads"


def test_no_proof_with_three_files_or_one_has_no_ellipsis(repo):
    repo.follows()
    repo.write("app/a.py", "X = 1\n")
    tail = " and no docs/proof/<part>/README.md changed here links a file this branch added to its folder"
    assert _check(repo) == ["no proof: product files changed (app/a.py)" + tail]
    repo.write("app/b.py", "X = 1\n")
    repo.write("app/c.py", "X = 1\n")
    assert _check(repo) == ["no proof: product files changed (app/a.py, app/b.py, app/c.py)" + tail]


def test_a_module_level_test_moved_into_a_class_elsewhere_is_free(repo):
    repo.edit("tests/test_a.py", "def test_moves():\n    assert 1 + 1 == 2\n", "")
    repo.write("tests/test_d.py", "class TestB:\n    def test_moves(self):\n        assert 1 + 1 == 2\n")
    assert _findings(repo) == []


def test_a_changed_frontend_test_is_compared_whole(repo):
    """1b-v-2 (1b-v-1's carried limit): a modified .ts test went unread (only a deleted one was a
    finding). No TS parser: any change to one is a finding, said as data ("expected value changed",
    the kind a changed blob has), a deleted assert included; an e2e helper too (review: a global
    setup reaches every spec). Product code beside them is not a test."""
    tests = ("frontend/src/lib/a.test.ts", "frontend/src/d.test.tsx", "frontend/e2e/b.spec.ts",
             "frontend/e2e/upload.ts", "frontend/src/lib/f.ts")
    for path in tests:
        repo.write(path, "test('a', () => { expect(f()).toBe(1) })\n")
    repo.commit()
    repo.git("update-ref", "refs/remotes/origin/main", "HEAD")
    for path in tests:
        repo.write(path, "test('a', () => {})\n")
    repo.write("frontend/src/lib/c.test.tsx", "test('c', () => {})\n")   # a new one asks for more: free
    assert _findings(repo) == [("frontend/e2e/b.spec.ts", "expected value changed"),
                               ("frontend/e2e/upload.ts", "expected value changed"),
                               ("frontend/src/d.test.tsx", "expected value changed"),
                               ("frontend/src/lib/a.test.ts", "expected value changed")]
    for path in tests[:4]:
        repo.write(path, "test('a', () => { expect(f()).toBe(1) })\n")
    repo.git("mv", "frontend/e2e/b.spec.ts", "frontend/e2e/c.spec.ts")   # renamed, same bytes: free
    assert _findings(repo) == []


# ---- child code needs a plant; a plant list needs a current run (1b-3c pre-merge audit) --------

CHILD = '''\
def _runs_in_child(fn):
    return fn


@_runs_in_child
def _child(out):
    data = out + 1
    return data


def parent(x):
    return x
'''


def test_child_code_needs_a_plant_inside_it_and_a_run_newer_than_both(repo):
    """mutmut never mutates `@_runs_in_child`, so its record's "0 survivors" says nothing there: a
    blind plant found a branch no test saw (1b-3c S12). A changed child function needs a plant row
    whose `old` lies inside it, and the list's plants.txt must be newer than every file its rows
    name (else the CAUGHT lines are an older code's)."""
    repo.write("app/child.py", CHILD)
    repo.commit("child")
    repo.git("update-ref", "refs/remotes/origin/main", "HEAD")
    repo.follows()
    repo.write("docs/proof/p/README.md", "[plants](plants.txt)\n")
    repo.write("docs/proof/p/plants.txt", "run\n")
    repo.edit("app/child.py", "data = out + 1", "data = out + 2")
    unplanted = ("child code without a plant: app/child.py::_child changed (mutmut never mutates "
                 "`@_runs_in_child`); add a row to this branch's docs/proof/<part>/plants.py "
                 "whose `old` lies inside it, and run it")
    assert _check(repo) == [unplanted]
    row = ('PLANTS = [{"name": "n", "file": "app/child.py", "old": "%s", "new": "x = 0",'
           ' "tests": ["tests/test_a.py"]}]\n')
    repo.write("docs/proof/p/plants.py", row % "return x")   # a plant in another function, never run
    assert _check(repo) == [unplanted, "stale plants: docs/proof/p/plants.txt last changed before "
                            "docs/proof/p/plants.py, which docs/proof/p/plants.py names: run it again"]
    repo.write("docs/proof/p/plants.py", row % "data = out + 2")
    repo.write("docs/proof/p/plants.txt", "run 2\n")
    assert _check(repo) == []
    repo.write("tests/test_a.py", BASE_TEST + "\n\ndef test_new():\n    assert 1\n")   # moved on
    assert _check(repo) == ["stale plants: docs/proof/p/plants.txt last changed before "
                            "tests/test_a.py, which docs/proof/p/plants.py names: run it again"]
    repo.write("docs/proof/p/plants.txt", "run 3\n")
    assert _check(repo) == []
    repo.edit("app/child.py", "return x", "return x + 1")   # parent code: no plant asked
    repo.write("docs/proof/p/plants.txt", "run 4\n")
    repo.write("docs/proof/p/README.md", "[plants](plants.txt) after the parent's change\n")
    assert _check(repo) == []


def _child_repo(repo, plants: str | None = None):
    repo.write("app/child.py", CHILD)
    repo.commit("child")
    repo.git("update-ref", "refs/remotes/origin/main", "HEAD")
    repo.follows()
    repo.write("docs/proof/p/README.md", "[plants](plants.txt)\n")
    repo.write("docs/proof/p/plants.txt", "run\n")
    if plants is not None:
        repo.write("docs/proof/p/plants.py", plants)


def test_a_moved_or_commented_child_function_asks_nothing_and_a_new_one_asks_a_plant(repo):
    """Second review of the guard: a renamed file read as every child function changed; a comment
    is no change (ast.dump); a child function the branch adds is changed code too, also when it is
    decorated through its module (`@cc._runs_in_child`)."""
    _child_repo(repo)
    repo.git("mv", "app/child.py", "app/kid.py")
    repo.edit("app/kid.py", "data = out + 1", "data = out + 1   # a comment")
    assert _check(repo) == []
    repo.write("app/new.py", "import cc\n\n\n@cc._runs_in_child\ndef _spawned(x):\n    return x\n")
    repo.write("docs/proof/p/README.md", "[plants](plants.txt) with new.py\n")
    assert _check(repo) == ["child code without a plant: app/new.py::_spawned changed (mutmut "
                            "never mutates `@_runs_in_child`); add a row to this branch's "
                            "docs/proof/<part>/plants.py whose `old` lies inside it, and run it"]


@pytest.mark.parametrize(("plants", "why"), [
    ("PLANTS = [\n", "it doesn't parse"),
    ("PLANTS = [dict(name='n')]\n", "its PLANTS isn't a literal"),
    ("PLANTS = [{'name': 'n', 'file': 'app/child.py', 'old': 'x', 'new': 'y', 'tests': None}]\n",
     "a row's tests aren't a list"),
    ("PLANTS = [1]\n", "its PLANTS isn't a list of rows"),
])
def test_a_plant_list_the_gate_cant_read_is_named_never_a_traceback(repo, plants, why):
    _child_repo(repo, plants)
    assert _check(repo) == [f"unreadable plants: docs/proof/p/plants.py ({why})"]


def test_a_plant_list_never_run_on_the_branch_is_stale(repo):
    """Second holdout (h3 MISSED): every case had a plants.txt from the start; a list with none on
    the branch is a run never made."""
    repo.write("app/child.py", CHILD)
    repo.commit("child")
    repo.git("update-ref", "refs/remotes/origin/main", "HEAD")
    repo.follows()
    repo.write("docs/proof/p/plants.py", 'PLANTS = [{"name": "n", "file": "app/child.py", '
               '"old": "return x", "new": "x = 0", "tests": ["tests/test_a.py"]}]\n')
    assert _check(repo) == ["stale plants: docs/proof/p/plants.txt last changed before "
                            "docs/proof/p/plants.py, which docs/proof/p/plants.py names: run it again"]


def test_an_annotated_plant_list_is_read(repo):
    _child_repo(repo)
    repo.edit("app/child.py", "data = out + 1", "data = out + 2")
    # a docstring, an attribute target and a bare annotation come first (the record's survivors)
    repo.write("docs/proof/p/plants.py", '"""Plants."""\nns.attr = 1\nPLANTS: list\n'
               'PLANTS: list = [{"name": "n", "file": "app/child.py", '
               '"old": "data = out + 2", "new": "data = 0", "tests": ["tests/test_a.py"]}]\n')
    repo.commit()
    repo.write("docs/proof/p/plants.txt", "run 2\n")
    assert _check(repo) == []


CHILD2 = CHILD + '''

@_runs_in_child
def _child2(out):
    data = out + 3
    return data
'''


@pytest.mark.parametrize(("old", "found"), [
    (None, True),                              # the unchanged _child before it stops no search
    ("data = out + 4\\n    return data", False),   # an `old` over two lines inside it
    ("@_runs_in_child", True),                 # the decorator line is outside the function
])
def test_each_changed_child_function_is_read_whole_from_its_def(repo, old, found):
    repo.write("app/child.py", CHILD2)
    repo.commit("child")
    repo.git("update-ref", "refs/remotes/origin/main", "HEAD")
    repo.follows()
    repo.write("docs/proof/p/README.md", "[plants](plants.txt)\n")
    repo.edit("app/child.py", "data = out + 3", "data = out + 4")
    if old:
        repo.write("docs/proof/p/plants.py", 'PLANTS = [{"name": "n", "file": "app/child.py", '
                   f'"old": "{old}", "new": "x = 0", "tests": ["tests/test_a.py"]}}]\n')
    repo.write("docs/proof/p/plants.txt", "run\n")
    assert _check(repo) == (["child code without a plant: app/child.py::_child2 changed (mutmut "
                             "never mutates `@_runs_in_child`); add a row to this branch's "
                             "docs/proof/<part>/plants.py whose `old` lies inside it, and run it"]
                            if found else [])


def test_a_run_is_stale_after_its_plants_file_or_a_tests_node_file_moves(repo):
    """The record's survivors: a row's `file` and a node id's file count as named; a row may name
    no tests, or a test file not in the repo."""
    _child_repo(repo, 'PLANTS = [{"name": "n", "file": "app/child.py", "old": "return x", '
                '"new": "x = 0", "tests": ["tests/test_a.py::test_x", "tests/test_gone.py"]},\n'
                '{"name": "m", "file": "app/core.py", "old": "X = 1", "new": "X = 2"}]\n')
    assert _check(repo) == []
    stale = ("stale plants: docs/proof/p/plants.txt last changed before {}, which "
             "docs/proof/p/plants.py names: run it again")
    repo.write("tests/test_a.py", BASE_TEST + "\n\ndef test_x():\n    assert 1\n")
    assert _check(repo) == [stale.format("tests/test_a.py")]
    repo.write("docs/proof/p/plants.txt", "run 2\n")
    assert _check(repo) == []
    repo.edit("app/core.py", "X = 1", "X = 3")
    repo.write("docs/proof/p/README.md", "[plants](plants.txt) after core\n")
    assert _check(repo) == [stale.format("app/core.py")]


def test_a_deleted_list_is_never_read_and_an_unreadable_one_stops_no_other(repo):
    repo.write("docs/proof/old/plants.py", "PLANTS = []\n")
    _child_repo(repo, 'PLANTS = [{"name": "n", "file": "app/child.py", "old": "return x", '
                '"new": "x = 0", "tests": ["tests/test_a.py"]}]\n')
    repo.git("rm", "-q", "docs/proof/old/plants.py")
    assert _check(repo) == []
    repo.write("docs/proof/a/plants.py", "PLANTS = [\n")
    repo.write("tests/test_a.py", BASE_TEST + "\n\ndef test_x():\n    assert 1\n")
    assert _check(repo) == ["unreadable plants: docs/proof/a/plants.py (it doesn't parse)",
                            "stale plants: docs/proof/p/plants.txt last changed before "
                            "tests/test_a.py, which docs/proof/p/plants.py names: run it again"]
