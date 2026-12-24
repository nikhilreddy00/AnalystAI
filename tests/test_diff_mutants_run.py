"""scripts/diff_mutants.py's CLI, runner, record and picker, each branch pinned (PR #73: its own
record run left ~100 survivors outside the generator; every one here is a line no test read).
Since PR #73's audit everything is read from a pinned HEAD, never the work tree or user config."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

import scripts.diff_mutants as dm
from tests.test_diff_mutants import _commit, _fake_run, _git, _repo

ROOT = Path(__file__).resolve().parents[1]


def test_the_script_prints_its_use_and_exits_2_with_no_base_or_an_option():
    for argv in ([], ["-x"], ["--check"]):   # run as a script: it finds `scripts` on its own
        got = subprocess.run([sys.executable, "scripts/diff_mutants.py", *argv], cwd=ROOT,
                             capture_output=True, text=True, timeout=60)
        assert got.returncode == 2, (argv, got.stderr)
        assert got.stdout.startswith("    uv run python scripts/diff_mutants.py <base>  "), got.stdout
        assert "--check" in got.stdout and "--list" in got.stdout


def test_an_empty_or_unknown_base_is_refused_in_both_scripts(tmp_path, capsys):
    """PR #73's audit: an empty base was an empty diff and a pass; mutation.py's `_at("", f)` read
    the index and passed."""
    base, rev = _repo(tmp_path, {"scripts/x.py": "A = 1\n"})
    for bad in ("", "nope"):
        with pytest.raises(SystemExit) as e:
            dm.resolve(bad, tmp_path)
        assert e.value.code == 2
        assert capsys.readouterr().out == f"diff_mutants: {bad!r} names no commit\n"
        got = subprocess.run([sys.executable, "scripts/mutation.py", "--check", bad], cwd=ROOT,
                             capture_output=True, text=True, timeout=120)
        assert got.returncode == 2 and "names no commit" in got.stderr, (bad, got.stderr)
    # a base past HEAD's history: its merge-base, HEAD pinned
    side = _commit(tmp_path, {"scripts/y.py": "B = 1\n"})
    _git(tmp_path, "checkout", "-q", rev)
    assert dm.resolve(side, tmp_path) == (rev, rev) and dm.resolve(base, tmp_path) == (base, rev)
    assert dm.resolve("whole:scripts/x.py", tmp_path) == ("whole:scripts/x.py", rev)   # as given


def test_main_sends_each_command_to_its_own_and_lists_each_mutants_tests(monkeypatch, capsys):
    monkeypatch.setattr(dm, "resolve", lambda base: (base, "r"))
    monkeypatch.setattr(dm, "check", lambda base, root, rev: 7 if (base, rev) == ("b", "r") else -1)
    monkeypatch.setattr(dm, "run", lambda base, root, rev: 5 if (base, rev) == ("b", "r") else -1)
    assert dm.main(["b", "--check"]) == 7 and dm.main(["b"]) == 5 and dm.main(["b", "x"]) == 5
    a = dm.Mutant("scripts/a.py", 1, "stmt", "Expr", "", (1, 1))
    z = dm.Mutant("scripts/z.sh", 2, "delete", "", "", (1, 2))
    monkeypatch.setattr(dm, "mutants", lambda base, root, rev: [a, z])
    monkeypatch.setattr(dm, "keyed", lambda ms, root, rev: {"ka": a, "kz": z})
    monkeypatch.setattr(dm, "tests_for", lambda f, r, n, rev: ["tests/t1.py", "tests/t2.py"]
                        if f == "scripts/a.py" else [])
    assert dm.main(["b", "--list"]) == 0
    assert capsys.readouterr().out == "ka  [tests/t1.py tests/t2.py]\nkz  [UNTESTED]\n"


def test_pytest_runs_its_tests_exactly(monkeypatch, tmp_path):
    seen = []

    class P:
        pid = 0

        def __init__(self, cmd, **kw):
            seen.append((cmd, kw))
            kw["stdout"].write("out")

        def wait(self, timeout=None):
            return 3
    monkeypatch.setattr(dm.subprocess, "Popen", P)
    wt = tmp_path / "mut"
    wt.mkdir()
    code, secs, out = dm._pytest(wt, ["tests/test_x.py"], 9)
    assert (code, out) == (3, "out") and 0 <= secs < 5
    cmd, kw = seen[0]
    assert cmd == [sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:warnings", "-p",
                   "no:cacheprovider", dm.basetemp(wt), "tests/test_x.py"]
    assert kw["cwd"] == wt and kw["start_new_session"] is True
    assert kw["env"]["PYTEST_DEBUG_TEMPROOT"] == str(tmp_path / "tmp")
    # TMPDIR is the machine's: a longer one put forkserver's socket past AF_UNIX's 104 chars
    assert kw["env"].get("TMPDIR") == dm.os.environ.get("TMPDIR")


def test_the_check_names_each_gap_and_passes_only_with_none(monkeypatch, tmp_path, capsys):
    root, base, rev = _fake_run(monkeypatch, tmp_path, "A = [1, 2]\n", lambda s: 1)
    assert dm.check(base, root, rev) == 1
    out = capsys.readouterr().out
    assert out.count("UNRECORDED  ") == 2 and "2 of 2 mutants neither killed" in out
    assert "uncommitted" not in out
    (root / "scripts/x.py").write_text("A = [1]\n")   # the work tree's edit: said, never mutated
    note = "diff_mutants: uncommitted edits in scripts/, .githooks/ or tests/ are not mutated"
    assert dm.check(base, root, rev) == 1 and capsys.readouterr().out.startswith(note)
    assert dm.run(base, root, rev, workers=1) == 0 and capsys.readouterr().out.startswith(note)
    _git(root, "checkout", "-q", "--", "scripts/x.py")
    assert f"uv run python scripts/diff_mutants.py {base}" in out
    assert dm.check(base, root, rev := _commit(root)) == 0
    assert capsys.readouterr().out.endswith("diff_mutants: 2 mutants, each killed or named\n")
    gone = json.dumps(["scripts/gone.py", "0", "0", "B = 1 | drop-elt 1"])   # its file is gone
    rev = _commit(root, {dm.EQUIV: json.dumps({gone: "x"})})
    assert dm.check(base, root, rev) == 1
    assert f"ORPHAN  {gone}: its scope changed" in capsys.readouterr().out


def test_a_run_says_what_it_found_prints_no_kill_and_restores_each_file(monkeypatch, tmp_path,
                                                                       capsys):
    src = "A = [1, 2]\n"
    root, base, rev = _fake_run(monkeypatch, tmp_path, src, lambda s: 0 if "[(2)]" in s else 1)
    assert dm.run(base, root, rev, workers=2) == 1
    out = capsys.readouterr().out
    assert "KILLED" not in out and "NOT RUN" not in out and out.count("SURVIVED  ") == 1
    assert "killed 1, survived 1, untested 0, error 0 of 2; named equivalents 0 of 2" in out
    assert "a test for each, or its key in" in out and "left past" not in out
    assert all(p.read_text() == src for p in tmp_path.glob("wt*/w/scripts/x.py"))   # restored
    root2, base2, rev2 = _fake_run(monkeypatch, tmp_path / "b", src, lambda s: 1)
    assert dm.run(base2, root2, rev2, workers=1) == 0
    assert "a test for each" not in capsys.readouterr().out


def test_an_empty_diff_says_so_and_a_usage_or_collection_error_is_exit_2(monkeypatch, tmp_path,
                                                                         capsys):
    base, rev = _repo(tmp_path / "e", {"docs/x.md": "x\n"})
    assert dm.run(base, tmp_path / "e", rev) == 0
    assert capsys.readouterr().out == "diff_mutants: no changed tooling lines\n"
    for code in (3, 4, 5):   # an internal error, a usage error, "no tests collected": no kill
        root, base, rev = _fake_run(monkeypatch, tmp_path / str(code), "A = [1, 2]\n",
                                    lambda s: (code, "FAILED x\n"))
        assert dm.run(base, root, rev, workers=1) == 2
        assert "ERROR  " in capsys.readouterr().out and not (root / dm.RECORD).read_text().strip(
            "[]\n")


def test_what_heads_clean_run_leaves_is_gone_before_the_first_mutant(monkeypatch, tmp_path):
    root, base, rev = _fake_run(monkeypatch, tmp_path, "A = [1, 2]\n", lambda s: 1)
    fake, seen = dm._pytest, []

    def leaves(w, t, timeout):
        seen.append((w / "left.txt").exists())
        (w / "left.txt").write_text("a test's\n")
        return fake(w, t, timeout)
    monkeypatch.setattr(dm, "_pytest", leaves)
    assert dm.run(base, root, rev, workers=1) == 0 and seen == [False, False, False]


def test_the_worker_count_defaults_to_the_disk_and_cpus(monkeypatch, tmp_path):
    root, base, rev = _fake_run(monkeypatch, tmp_path, "A = [1, 2]\n", lambda s: 1)
    monkeypatch.setattr(dm.os, "cpu_count", lambda: None)   # unknown: 2
    assert dm.run(base, root, rev) == 0
    assert len(list(tmp_path.glob("wt*"))) == 2
    root2, base2, rev2 = _fake_run(monkeypatch, tmp_path / "b", "A = [1, 2]\n", lambda s: 1)
    assert dm.run(base2, root2, rev2, workers=1) == 0
    assert len(list((tmp_path / "b").glob("wt*"))) == 1   # given, never the default
    root3, base3, rev3 = _fake_run(monkeypatch, tmp_path / "c", "A = [1, 2]\n", lambda s: 1)
    monkeypatch.setattr(dm.os, "cpu_count", lambda: 1)
    assert dm.run(base3, root3, rev3) == 0
    assert len(list((tmp_path / "c").glob("wt*"))) == 1


def test_a_red_head_prints_only_its_failure_lines_and_no_empty_set_runs(monkeypatch, tmp_path,
                                                                        capsys):
    root, base, rev = _fake_run(monkeypatch, tmp_path, "A = [1, 2]\n", lambda s: 1)
    monkeypatch.setattr(dm, "_pytest", lambda w, t, timeout: (
        1, 0.1, "..F\nFAILED tests/a.py::t\nERROR tests/b.py\n1 failed"))
    assert dm.run(base, root, rev, workers=1) == 2
    out = capsys.readouterr().out
    assert out.endswith("fail on HEAD (pytest exit 1)\nFAILED tests/a.py::t\nERROR tests/b.py\n")
    root2, base2, rev2 = _fake_run(monkeypatch, tmp_path / "b", "A = [1, 2]\n", lambda s: 1)
    sets = []
    real = dm._pytest
    monkeypatch.setattr(dm, "_pytest", lambda w, t, timeout: sets.append(tuple(t)) or real(w, t,
                                                                                            timeout))
    monkeypatch.setattr(dm, "tests_for", lambda f, r, n, rev: [])   # every line untested
    assert dm.run(base2, root2, rev2, workers=1) == 1 and sets == []   # no clean run of nothing
    assert "a test for each, or its key in" in capsys.readouterr().out


def test_the_added_lines_are_heads_in_scope_and_user_config_never_reaches_the_parse(tmp_path):
    """PR #73's audit: noprefix, colour and an external diff each parsed to no lines; an added
    `++ x` read as a header; the work tree's edits were mutated, HEAD's run."""
    _git(tmp_path, "init", "-q", "-b", "main")
    base = _commit(tmp_path, {**{f"scripts/{n}.py": "x = 1\ny = 2\n" for n in "abc"},
                              "scripts/run.sh": "#!/bin/sh\na\nb\nc\n"})
    rev = _commit(tmp_path, {
        "scripts/a.py": "x = 1\n",                        # a deletion only
        "scripts/b.py": "x = 1\ny = 2\nz = 3\n",
        "scripts/c.py": None,                             # deleted
        "scripts/d.py": "q = 1\n",
        "scripts/run.sh": "#!/bin/sh\n++ x\na\nb\nc\nd\n",   # `+++ x` in a hunk: a line, and
        # the next hunk still its file's
        "scripts/notes.txt": "no shebang\n",              # not code
        ".githooks/pre-push": "#!/bin/sh\nexit 0\n",      # the hooks: in scope
        "docs/x.py": "q = 1\n",                           # out of scope
        "tests/test_a.py": "t = 1\n"})                    # tests: never
    (tmp_path / "scripts/link.py").symlink_to("d.py")    # a symlink: never
    (tmp_path / "scripts/blob.py").write_bytes(b"\0\1")   # binary: numstat's `-`, no hunk
    rev = _commit(tmp_path)
    want = {"scripts/b.py": {3}, "scripts/d.py": {1}, "scripts/run.sh": {2, 6},
            ".githooks/pre-push": {1, 2}}
    (tmp_path / "scripts/d.py").unlink()                  # the work tree's: never read
    (tmp_path / "scripts/b.py").write_text("x = 1\n")
    assert dm.added_lines(base, tmp_path, rev) == want
    for k, v in (("diff.noprefix", "true"), ("color.diff", "always"), ("color.ui", "always"),
                 ("diff.external", "false"), ("diff.mnemonicPrefix", "true")):
        _git(tmp_path, "config", k, v)
    assert dm.added_lines(base, tmp_path, rev) == want
    assert dm.in_scope("scripts/link.py", tmp_path, rev) is False
    # a whole file: every line at HEAD; a name out of scope, gone, absolute or a link is refused
    assert dm.added_lines("whole:scripts/b.py,.githooks/pre-push", tmp_path, rev) == {
        "scripts/b.py": {1, 2, 3}, ".githooks/pre-push": {1, 2}}
    for bad in ("scripts/b.pyy", "docs/x.py", "scripts/c.py", str(tmp_path / "scripts/b.py"),
                "scripts/link.py", "scripts/../scripts/b.py", ""):
        with pytest.raises(SystemExit) as e:
            dm.added_lines(f"whole:scripts/b.py,{bad}", tmp_path, rev)
        assert e.value.code == 2, bad


def test_a_parse_that_misses_a_line_is_refused(monkeypatch, tmp_path):
    base, rev = _repo(tmp_path, {"scripts/x.py": "A = 1\nB = 2\n"})
    real = dm.git
    monkeypatch.setattr(dm, "git", lambda root, *a, **kw: real(root, *a, **kw).replace(
        "@@ -0,0 +1,2 @@", "@@ -0,0 +1 @@") if "-p" in a else real(root, *a, **kw))
    with pytest.raises(SystemExit) as e:
        dm.added_lines(base, tmp_path, rev)
    assert e.value.code == 2


def test_the_picker_takes_named_importers_a_shells_readers_and_its_own_test(monkeypatch,
                                                                             tmp_path):
    _, rev = _repo(tmp_path, {
        "scripts/m.py": "def b():\n    return 2\n\n\ndef a():\n    return 1\n",
        "scripts/run.sh": "#!/bin/sh\necho x\n",
        "tests/test_a.py": "from scripts.m import a\n",
        "tests/test_b.py": "from scripts.m import b\n",
        "tests/test_m.py": "import json\n",              # m.py's own, by name
        "tests/test_sh.py": 'S = ROOT / "scripts/run.sh"\n',
        "tests/test_odd.py": "x = 1\n",
        "tests/sub/test_deep.py": "from scripts.m import a\n"})   # not a test file of tests/
    (tmp_path / "tests/test_new.py").write_text("from scripts.m import a\n")   # uncommitted
    assert dm.tests_for("scripts/m.py", tmp_path, 6, rev) == ["tests/test_m.py", "tests/test_a.py"]
    assert dm.tests_for("scripts/m.py", tmp_path, 2, rev) == ["tests/test_m.py", "tests/test_b.py"]
    assert dm.tests_for("scripts/m.py", tmp_path, 5, rev) == ["tests/test_m.py", "tests/test_a.py"]
    assert dm.tests_for("scripts/m.py", tmp_path, None, rev) == [
        "tests/test_m.py", "tests/test_a.py", "tests/test_b.py"]   # no line: all
    assert dm.tests_for("scripts/run.sh", tmp_path, 2, rev) == ["tests/test_sh.py"]   # unparsed
    monkeypatch.setitem(dm.OWN_TEST, "scripts/run.sh", ("tests/test_odd.py", "tests/test_x.py"))
    dm.tests_for.cache_clear()
    assert dm.tests_for("scripts/run.sh", tmp_path, 2, rev) == ["tests/test_odd.py",
                                                                "tests/test_sh.py"]
    dm.tests_for.cache_clear()


def test_a_shell_file_in_the_diff_is_mutated_as_shell_and_the_work_tree_never(tmp_path):
    base, rev = _repo(tmp_path, {"scripts/run.sh": "#!/bin/sh\nexit 1\n",
                                 "scripts/x.py": "A = [1, 2]\n"})
    (tmp_path / "scripts/x.py").write_text("A = [1, 2, 3]\nB = 1 or 2\n")   # uncommitted
    assert {(m.file, m.op, m.source) for m in dm.mutants(base, tmp_path, rev)} == {
        ("scripts/run.sh", "delete", "#!/bin/sh\n:\n"),
        ("scripts/run.sh", "exit", "#!/bin/sh\nexit 0\n"),
        ("scripts/x.py", "drop-elt", "A = [(2)]\n"), ("scripts/x.py", "drop-elt", "A = [(1)]\n")}


def test_after_a_disk_stop_no_mutant_runs_none_is_printed_and_nothing_is_recorded(
        monkeypatch, tmp_path, capsys):
    root, base, rev = _fake_run(monkeypatch, tmp_path, "A = [1, 2, 3]\n", lambda s: 1)
    real, ran = dm._pytest, []

    def counted(w, t, timeout):
        if (w / "scripts/x.py").read_text() != "A = [1, 2, 3]\n":
            ran.append(1)
        return real(w, t, timeout)
    monkeypatch.setattr(dm, "_pytest", counted)
    monkeypatch.setattr(dm, "free_gb", lambda: 1.0 if ran else 100.0)   # short after the first
    assert dm.run(base, root, rev, workers=1) == 2
    out = capsys.readouterr().out
    assert len(ran) == 1 and out.count("DISK  ") == 1 and "NOT RUN" not in out
    # the one that ran: its tests failed with no words, the disk short after (never a kill)
    assert '| drop-elt 1"]' in next(ln for ln in out.splitlines() if ln.startswith("DISK  "))
    assert "the disk ran short" in out and not (root / dm.RECORD).exists()


def test_a_script_test_alone_is_the_own_test_and_the_hooks_are_in_scope(tmp_path):
    _, rev = _repo(tmp_path, {"scripts/m.py": "A = 1\n",
                              "tests/test_m_script.py": "X = 1\n",   # by its name alone
                              ".githooks/pre-push": "#!/bin/sh\nexit 0\n"})
    assert dm.tests_for("scripts/m.py", tmp_path, 1, rev) == ["tests/test_m_script.py"]
    (tmp_path / ".githooks/pre-push").chmod(0o755)   # the real hook's mode
    rev = _commit(tmp_path)
    assert dm.tracked(tmp_path, rev)[".githooks/pre-push"] == "100755"
    assert dm.in_scope(".githooks/pre-push", tmp_path, rev) is True


# ROOT is a checkout's top: mutmut's copy is a folder inside a worktree, where git reads a
# pathspec from that folder (PR #73: red there only), or no repo at all (AWS)
_TOP = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--show-prefix"], capture_output=True,
                      text=True)
_IN_GIT = _TOP.returncode == 0 and _TOP.stdout.strip() == ""


@pytest.mark.skipif(not _IN_GIT, reason="reads this checkout's git; this copy isn't one")
def test_the_generators_own_tests_run_on_each_of_its_mutants():
    assert dm.tests_for("scripts/diff_mutants.py", ROOT, 70, dm.git(ROOT, "rev-parse", "HEAD")
                        .strip())[:3] == list(dm.OWN_TEST["scripts/diff_mutants.py"])


def test_a_gated_files_mutmut_function_is_skipped_and_its_neighbour_is_not(monkeypatch):
    src = "def a():\n    return [1, 2]\n\n\ndef b():\n    return [1, 2]\n"
    monkeypatch.setattr(dm, "GATED", {"scripts/g.py"})
    monkeypatch.setattr(dm, "functions_touching", lambda text, changed: ["a"])
    assert {m.line for m in dm.python_mutants("scripts/g.py", src, {2, 6})} == {6}


def test_an_edit_whose_text_isnt_its_node_is_no_mutant(monkeypatch):
    """A kept segment at a wrong position (f-strings on 3.11) would splice other code in."""
    monkeypatch.setattr(dm, "_seg", lambda text, n: "(3)")
    assert dm.python_mutants("scripts/x.py", "A = [1, 2]\n", {1}) == []   # its dump differs
    monkeypatch.setattr(dm, "_seg", lambda text, n: "(1,")
    assert dm.python_mutants("scripts/x.py", "A = [1, 2]\n", {1}) == []   # it doesn't parse
    monkeypatch.undo()
    assert len(dm.python_mutants("scripts/x.py", "A = [1, 2]\n", {1})) == 2


def test_the_hooks_detached_readers_run_exactly_in_their_worktree(monkeypatch, tmp_path):
    """push_checks.detached: its pytest argv, cwd and env, and its exit (diff_mutants)."""
    from contextlib import contextmanager

    import scripts.mutation as mutation
    import scripts.push_checks as pc
    wt = tmp_path / "mut"
    wt.mkdir()

    @contextmanager
    def fake_wt(ref="HEAD"):
        yield wt
    monkeypatch.setattr(mutation, "worktree", fake_wt)
    monkeypatch.setattr(pc, "git_readers", lambda w: ["tests/test_g.py"])
    monkeypatch.setattr(mutation, "runnable", lambda f: [])   # the first run alone (the copy's:
    seen = []                                                  # test_push_checks)
    monkeypatch.setattr(pc.subprocess, "run", lambda cmd, **kw: seen.append((cmd, kw)) or
                        subprocess.CompletedProcess(cmd, 4))
    assert pc.detached() == 4
    root = Path(pc.__file__).resolve().parents[1]
    cmd, kw = seen[0]
    assert cmd == [str(root / ".venv/bin/python"), "-m", "pytest", "-q", "-n", "8", "-p",
                   "no:cacheprovider", mutation.basetemp(wt), "tests/test_g.py"]
    assert kw["cwd"] == wt and kw["env"]["PYTEST_DEBUG_TEMPROOT"] == str(tmp_path / "tmp")
