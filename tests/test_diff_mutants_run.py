"""scripts/diff_mutants.py's CLI, runner, record and picker, each branch pinned (PR #73: its own
record run left ~100 survivors outside the generator; every one here is a line no test read)."""
import json
import subprocess
import sys
from pathlib import Path

import scripts.diff_mutants as dm
from tests.test_diff_mutants import _fake_run, _git

ROOT = Path(__file__).resolve().parents[1]


def test_the_script_prints_its_use_and_exits_2_with_no_base_or_an_option():
    for argv in ([], ["-x"], ["--check"]):   # run as a script: it finds `scripts` on its own
        got = subprocess.run([sys.executable, "scripts/diff_mutants.py", *argv], cwd=ROOT,
                             capture_output=True, text=True, timeout=60)
        assert got.returncode == 2, (argv, got.stderr)
        assert got.stdout.startswith("    uv run python scripts/diff_mutants.py <base>  "), got.stdout
        assert "--check" in got.stdout and "--list" in got.stdout


def test_main_sends_each_command_to_its_own_and_lists_each_mutants_tests(monkeypatch, capsys):
    monkeypatch.setattr(dm, "check", lambda base: 7 if base == "b" else -1)
    monkeypatch.setattr(dm, "run", lambda base: 5 if base == "b" else -1)
    assert dm.main(["b", "--check"]) == 7 and dm.main(["b"]) == 5 and dm.main(["b", "x"]) == 5
    a = dm.Mutant("scripts/a.py", 1, "stmt", "Expr", "")
    z = dm.Mutant("scripts/z.sh", 2, "delete", "", "")
    monkeypatch.setattr(dm, "mutants", lambda base: [a, z])
    monkeypatch.setattr(dm, "keyed", lambda ms: {"ka": a, "kz": z})
    monkeypatch.setattr(dm, "tests_for", lambda f, r, n: ["tests/t1.py", "tests/t2.py"]
                        if f == "scripts/a.py" else [])
    assert dm.main(["b", "--list"]) == 0
    assert capsys.readouterr().out == "ka  [tests/t1.py tests/t2.py]\nkz  [UNTESTED]\n"


def test_pytest_runs_its_tests_exactly_and_a_timeout_is_minus_one(monkeypatch, tmp_path):
    seen = []

    def fake(cmd, **kw):
        seen.append((cmd, kw["cwd"], kw["timeout"]))
        if kw["timeout"] == 1:
            raise subprocess.TimeoutExpired(cmd, 1)
        return subprocess.CompletedProcess(cmd, 3, "out", "err")
    monkeypatch.setattr(dm.subprocess, "run", fake)
    wt = tmp_path / "mut"
    wt.mkdir()
    code, secs, out = dm._pytest(wt, ["tests/test_x.py"], 9)
    assert (code, out) == (3, "outerr") and 0 <= secs < 5
    assert seen[0] == ([sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:warnings", "-p",
                        "no:cacheprovider", dm.basetemp(wt), "tests/test_x.py"], wt, 9)
    code, secs, out = dm._pytest(wt, ["tests/test_x.py"], 1)
    assert (code, out) == (-1, "") and 0 <= secs < 5


def test_the_check_names_each_gap_and_passes_only_with_none(monkeypatch, tmp_path, capsys):
    root = _fake_run(monkeypatch, tmp_path, "A = [1, 2]\n", lambda s: 1)
    assert dm.check("base", root) == 1
    out = capsys.readouterr().out
    assert out.count("UNRECORDED  ") == 2 and "2 of 2 mutants neither killed" in out
    assert "uv run python scripts/diff_mutants.py base" in out
    assert dm.run("base", root, workers=1) == 0 and dm.check("base", root) == 0
    assert capsys.readouterr().out.endswith("diff_mutants: 2 mutants, each killed or named\n")
    gone = json.dumps(["scripts/gone.py", "B = 1", "drop-elt", "1"])   # its file is gone
    (root / "docs/mutation").mkdir(parents=True, exist_ok=True)
    (root / dm.EQUIV).write_text(json.dumps({gone: "x"}))
    assert dm.check("base", root) == 1
    assert f"ORPHAN  {gone}: its line is gone" in capsys.readouterr().out


def test_a_run_says_what_it_found_prints_no_kill_and_restores_each_file(monkeypatch, tmp_path,
                                                                       capsys):
    src = "A = [1, 2]\n"
    root = _fake_run(monkeypatch, tmp_path, src, lambda s: 0 if "[2]" in s else 1)
    assert dm.run("base", root, workers=2) == 1
    out = capsys.readouterr().out
    assert "KILLED" not in out and "NOT RUN" not in out and out.count("SURVIVED  ") == 1
    assert "killed 1, survived 1, untested 0, error 0 of 2; named equivalents 0 of 2" in out
    assert "a test for each, or its key in" in out and "left past" not in out
    assert all(p.read_text() == src for p in tmp_path.glob("wt*/scripts/x.py"))   # restored
    root2 = _fake_run(monkeypatch, tmp_path / "b", src, lambda s: 1)
    assert dm.run("base", root2, workers=1) == 0
    assert "a test for each" not in capsys.readouterr().out


def test_an_empty_diff_says_so_and_a_usage_or_collection_error_is_exit_2(monkeypatch, tmp_path,
                                                                         capsys):
    monkeypatch.setattr(dm, "added_lines", lambda base, r: {})
    assert dm.run("base", tmp_path) == 0
    assert capsys.readouterr().out == "diff_mutants: no changed tooling lines\n"
    for code in (4, 5):   # pytest's usage error and "no tests collected": never a kill
        root = _fake_run(monkeypatch, tmp_path / str(code), "A = [1, 2]\n", lambda s: code)
        assert dm.run("base", root, workers=1) == 2
        assert "ERROR  " in capsys.readouterr().out
    root = _fake_run(monkeypatch, tmp_path / "k", "A = [1, 2]\n", lambda s: 3)
    assert dm.run("base", root, workers=1) == 0   # any other red is a kill


def test_the_worker_count_defaults_to_the_disk_and_cpus(monkeypatch, tmp_path):
    root = _fake_run(monkeypatch, tmp_path, "A = [1, 2]\n", lambda s: 1)
    monkeypatch.setattr(dm.os, "cpu_count", lambda: None)   # unknown: 2
    assert dm.run("base", root) == 0
    assert len(list(tmp_path.glob("wt*"))) == 2
    root2 = _fake_run(monkeypatch, tmp_path / "b", "A = [1, 2]\n", lambda s: 1)
    assert dm.run("base", root2, workers=1) == 0
    assert len(list((tmp_path / "b").glob("wt*"))) == 1   # given, never the default


def test_the_disk_floors_hold_at_their_edges(monkeypatch, tmp_path, capsys):
    src = "A = [1, 2]\n"
    root = _fake_run(monkeypatch, tmp_path, src, lambda s: (1, "no words"))
    monkeypatch.setattr(dm, "free_gb", lambda: 6.0)   # past one worktree (4), under two
    assert dm.run("base", root, workers=1) == 0   # short of 2× without the words: no stop
    root = _fake_run(monkeypatch, tmp_path / "b", src, lambda s: (1, dm.DISK_FULL))
    monkeypatch.setattr(dm, "free_gb", lambda: 8.0)   # the words at exactly 2×: no stop
    assert dm.run("base", root, workers=1) == 0
    root = _fake_run(monkeypatch, tmp_path / "c", src, lambda s: 1)
    monkeypatch.setattr(dm, "free_gb", lambda: 4.0)   # exactly one worktree's need: runs
    assert dm.run("base", root, workers=1) == 0
    assert "disk ran short" not in capsys.readouterr().out


def test_a_red_head_prints_only_its_failure_lines_and_no_empty_set_runs(monkeypatch, tmp_path,
                                                                        capsys):
    root = _fake_run(monkeypatch, tmp_path, "A = [1, 2]\n", lambda s: 1)
    monkeypatch.setattr(dm, "_pytest", lambda w, t, timeout: (
        1, 0.1, "..F\nFAILED tests/a.py::t\nERROR tests/b.py\n1 failed"))
    assert dm.run("base", root, workers=1) == 2
    out = capsys.readouterr().out
    assert out.endswith("fail on HEAD (pytest exit 1)\nFAILED tests/a.py::t\nERROR tests/b.py\n")
    root2 = _fake_run(monkeypatch, tmp_path / "b", "A = [1, 2]\n", lambda s: 1)
    sets = []
    real = dm._pytest
    monkeypatch.setattr(dm, "_pytest", lambda w, t, timeout: sets.append(tuple(t)) or real(w, t,
                                                                                            timeout))
    monkeypatch.setattr(dm, "tests_for", lambda f, r, n: [])   # every line untested
    assert dm.run("base", root2, workers=1) == 1 and sets == []   # no clean run of nothing


def test_the_added_lines_skip_a_deletion_only_file_and_one_gone_from_the_work_tree(tmp_path):
    _git(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / "scripts").mkdir()
    for name in ("a.py", "b.py", "c.py"):
        (tmp_path / "scripts" / name).write_text("x = 1\ny = 2\n")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "base")
    base = _git(tmp_path, "rev-parse", "HEAD")
    (tmp_path / "scripts/a.py").write_text("x = 1\n")          # a deletion only
    (tmp_path / "scripts/b.py").write_text("x = 1\ny = 2\nz = 3\n")
    (tmp_path / "scripts/c.py").unlink()                        # deleted in git
    (tmp_path / "scripts/d.py").write_text("q = 1\n")
    (tmp_path / ".githooks").mkdir()
    (tmp_path / ".githooks/pre-push").write_text("#!/bin/sh\nexit 0\n")   # the hooks: in scope
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs/x.py").write_text("q = 1\n")                         # out of scope
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "work")
    (tmp_path / "scripts/d.py").unlink()                        # gone from the work tree only
    assert dm.added_lines(base, tmp_path) == {"scripts/b.py": {3}, ".githooks/pre-push": {1, 2}}
    assert dm.in_scope("scripts/d.py", tmp_path) is False
    # a whole file: every line, no git; a file out of scope or gone is none
    assert dm.added_lines("whole:scripts/b.py,scripts/d.py,docs/x.md", tmp_path) == {
        "scripts/b.py": {1, 2, 3}}


def test_the_picker_takes_named_importers_a_shells_readers_and_its_own_test(monkeypatch,
                                                                             tmp_path):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "scripts/m.py").write_text("def b():\n    return 2\n\n\ndef a():\n    return 1\n")
    (tmp_path / "scripts/run.sh").write_text("#!/bin/sh\necho x\n")
    (tmp_path / "tests/test_a.py").write_text("from scripts.m import a\n")
    (tmp_path / "tests/test_b.py").write_text("from scripts.m import b\n")
    (tmp_path / "tests/test_m.py").write_text("import json\n")   # m.py's own, by name
    (tmp_path / "tests/test_sh.py").write_text('S = ROOT / "scripts/run.sh"\n')
    (tmp_path / "tests/test_odd.py").write_text("x = 1\n")
    dm._tests.cache_clear()
    dm.tests_for.cache_clear()
    assert dm.tests_for("scripts/m.py", tmp_path, 6) == ["tests/test_m.py", "tests/test_a.py"]
    assert dm.tests_for("scripts/m.py", tmp_path, 2) == ["tests/test_m.py", "tests/test_b.py"]
    assert dm.tests_for("scripts/m.py", tmp_path, 5) == ["tests/test_m.py", "tests/test_a.py"]
    assert dm.tests_for("scripts/m.py", tmp_path) == ["tests/test_m.py", "tests/test_a.py",
                                                       "tests/test_b.py"]   # no line: all
    assert dm.tests_for("scripts/run.sh", tmp_path, 2) == ["tests/test_sh.py"]   # never parsed
    monkeypatch.setitem(dm.OWN_TEST, "scripts/run.sh", "tests/test_odd.py")
    dm.tests_for.cache_clear()
    assert dm.tests_for("scripts/run.sh", tmp_path, 2) == ["tests/test_odd.py", "tests/test_sh.py"]
    dm.tests_for.cache_clear()
    dm._tests.cache_clear()


def test_a_shell_file_in_the_diff_is_mutated_as_shell(monkeypatch, tmp_path):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/run.sh").write_text("#!/bin/sh\nexit 1\n")
    (tmp_path / "scripts/x.py").write_text("A = [1, 2]\n")
    monkeypatch.setattr(dm, "added_lines", lambda base, r: {"scripts/run.sh": {2},
                                                            "scripts/x.py": {1}})
    assert {(m.file, m.op) for m in dm.mutants("base", tmp_path)} == {
        ("scripts/run.sh", "delete"), ("scripts/run.sh", "exit"), ("scripts/x.py", "drop-elt")}


def test_after_a_disk_stop_no_mutant_runs_none_is_printed_and_nothing_is_recorded(
        monkeypatch, tmp_path, capsys):
    root = _fake_run(monkeypatch, tmp_path, "A = [1, 2, 3]\n", lambda s: 1)
    real, ran = dm._pytest, []

    def counted(w, t, timeout):
        if (w / "scripts/x.py").read_text() != "A = [1, 2, 3]\n":
            ran.append(1)
        return real(w, t, timeout)
    monkeypatch.setattr(dm, "_pytest", counted)
    monkeypatch.setattr(dm, "free_gb", lambda: 1.0 if ran else 100.0)   # short after the first
    assert dm.run("base", root, workers=1) == 2
    out = capsys.readouterr().out
    assert len(ran) == 1 and out.count("DISK  ") == 1 and "NOT RUN" not in out
    assert "the disk ran short" in out and not (root / dm.RECORD).exists()


def test_an_untested_line_alone_asks_for_a_test_and_one_cpu_is_one_worker(monkeypatch,
                                                                          tmp_path, capsys):
    root = _fake_run(monkeypatch, tmp_path, "A = [1, 2]\n", lambda s: 1)
    monkeypatch.setattr(dm, "tests_for", lambda f, r, n: [])
    assert dm.run("base", root, workers=1) == 1
    assert "a test for each, or its key in" in capsys.readouterr().out
    monkeypatch.undo()
    root = _fake_run(monkeypatch, tmp_path / "b", "A = [1, 2]\n", lambda s: 1)
    monkeypatch.setattr(dm.os, "cpu_count", lambda: 1)
    assert dm.run("base", root) == 0
    assert len(list((tmp_path / "b").glob("wt*"))) == 1


def test_a_script_test_alone_is_the_own_test_and_the_hooks_are_in_scope(tmp_path):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / ".githooks").mkdir()
    (tmp_path / "scripts/m.py").write_text("A = 1\n")
    (tmp_path / "tests/test_m_script.py").write_text("X = 1\n")   # by its name alone
    (tmp_path / ".githooks/pre-push").write_text("#!/bin/sh\nexit 0\n")
    dm._tests.cache_clear()
    dm.tests_for.cache_clear()
    assert dm.tests_for("scripts/m.py", tmp_path, 1) == ["tests/test_m_script.py"]
    dm.tests_for.cache_clear()
    dm._tests.cache_clear()
    assert dm.in_scope(".githooks/pre-push", tmp_path) is True


def test_a_gated_files_mutmut_function_is_skipped_and_its_neighbour_is_not(monkeypatch):
    src = "def a():\n    return [1, 2]\n\n\ndef b():\n    return [1, 2]\n"
    monkeypatch.setattr(dm, "GATED", {"scripts/g.py"})
    monkeypatch.setattr(dm, "functions_touching", lambda text, changed: ["a"])
    assert {m.line for m in dm.python_mutants("scripts/g.py", src, {2, 6})} == {6}


def test_an_edit_that_doesnt_compile_is_no_mutant(monkeypatch):
    monkeypatch.setattr(dm, "_apply", lambda node, edit: dm.ast.Return())   # at module level
    assert dm.python_mutants("scripts/x.py", "A = [1, 2]\n", {1}) == []


def test_the_hooks_detached_readers_run_exactly_in_their_worktree(monkeypatch, tmp_path):
    """push_checks.detached: its pytest argv, cwd and env, and its exit (diff_mutants)."""
    from contextlib import contextmanager

    import scripts.mutation as mutation
    import scripts.push_checks as pc
    wt = tmp_path / "mut"
    wt.mkdir()

    @contextmanager
    def fake_wt():
        yield wt
    monkeypatch.setattr(mutation, "worktree", fake_wt)
    monkeypatch.setattr(pc, "git_readers", lambda w: ["tests/test_g.py"])
    seen = []
    monkeypatch.setattr(pc.subprocess, "run", lambda cmd, **kw: seen.append((cmd, kw)) or
                        subprocess.CompletedProcess(cmd, 4))
    assert pc.detached() == 4
    root = Path(pc.__file__).resolve().parents[1]
    cmd, kw = seen[0]
    assert cmd == [str(root / ".venv/bin/python"), "-m", "pytest", "-q", "-n", "8", "-p",
                   "no:cacheprovider", mutation.basetemp(wt), "tests/test_g.py"]
    assert kw["cwd"] == wt and kw["env"]["PYTEST_DEBUG_TEMPROOT"] == str(tmp_path / "tmp")
