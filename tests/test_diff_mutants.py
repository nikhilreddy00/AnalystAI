"""scripts/diff_mutants.py: mutants on the lines a branch adds to the tooling (retro 1b-3d-2,
P58-136 recurrence 5: the post-green audit's 11 of 11 holdouts survived in lines no generated
check read). Each operator on a fixed line, what is never mutated, and the run's verdicts."""
import json
import subprocess
from contextlib import contextmanager
from pathlib import Path

import scripts.diff_mutants as dm

SHELL = """#!/usr/bin/env bash
set -euo pipefail
# a comment
base=$(git merge-base HEAD origin/main)
echo "picked $(echo $a $b | wc -w) files, of $total"
if [ -n "$base" ]; then
  uv run pytest -q $touched \\
    tests/x.py
fi
readers=$(uv run x readers "$base") ||
  { echo "readers failed"; exit 1; }
cat <<'EOF'
$(rm -rf /) exit 3
EOF
night=$(gh run list)
"""


def _ops(ms):
    return {(m.line, m.op, m.token) for m in ms}


def test_the_shell_operators_on_fixed_lines_and_what_they_never_touch():
    ms = dm.shell_mutants(".githooks/x", SHELL, set(range(1, 16)))
    got = _ops(ms)
    assert (4, "delete", "") in got and (4, "drop-word", "$(git merge-base HEAD origin/main)") in got
    # an echo's literal text is no word; its $(…) and the words inside are
    assert {t for n, op, t in got if n == 5 and op == "drop-word"} == {
        "$(echo $a $b | wc -w)", "$a", "$b", "-w"}
    assert (6, "negate", "") in got and (7, "drop-word", "$touched") in got
    assert (9 - 1, "delete", "") not in got   # a `\` line's tail is part of its command
    assert (11, "exit", "exit 1") in got      # `{ echo …; exit 1; }` is code, never a closer
    assert (10, "drop-word", '"$base"') in got
    assert not [m for m in ms if m.line in (2 + 1, 9, 13, 14)]   # comment, fi, heredoc body
    swaps = {(m.line, m.token) for m in ms if m.op == "swap"}
    assert (4, 'echo "picked $(echo $a $b | wc -w) files') in swaps   # a statement with the next
    assert (6, "readers=$(uv run x readers \"$base\") ||") in swaps   # an if block is one
    assert (10, "cat <<'EOF'") in swaps and (12, "night=$(gh run list)") in swaps   # a heredoc too
    assert not [m for m in ms if m.op == "swap" and m.line in (13, 14)]   # its body is never one


PY = '''"""Doc."""
import sys


def f(xs, arg):
    """Its doc."""
    if arg.startswith("-"):
        print(f"{arg!r} is not a base")
        return 2
    ok = [p for p in xs if p] and len(xs) >= 1
    cmd = ["uvx", "pip-audit", "--no-deps"]
    return cmd if ok else None


if __name__ == "__main__":
    sys.exit(f(sys.argv, ""))
'''


def test_the_python_operators_on_fixed_lines_and_each_mutant_compiles():
    ms = dm.python_mutants("scripts/x.py", PY, set(range(1, 17)))
    got = _ops(ms)
    assert {("cond", "arg.startswith('-')=True"), ("cond", "arg.startswith('-')=False"),
            ("str", "'-'->''"), ("str", "'-'->'--'")} <= {(op, t) for n, op, t in got if n == 7}
    assert (9, "stmt", "Return") in got and (8, "stmt", "Expr") in got
    line10 = {(op, t) for n, op, t in got if n == 10}
    assert {("cond", "p=True"), ("cond", "p=False"), ("drop-conj", "len(xs) >= 1"),
            ("cmp", "GtE")} <= line10
    assert (11, "drop-elt", "'--no-deps'") in got
    assert (12, "cond", "ok=False") in got and (15, "cond", "__name__ == '__main__'=False") in got
    # docstrings and message text are never mutated; every mutant compiles and differs
    assert not [m for m in ms if m.line in (1, 6)]
    assert not [t for _, op, t in got if op == "str" and "base" in t]
    for m in ms:
        compile(m.source, "x", "exec")
        assert m.source != PY


def test_a_gated_files_mutmut_functions_are_left_to_mutmut_its_main_is_not():
    src = "def g(a):\n    return a + 1\n\n\nif __name__ == '__main__':\n    print(g(1))\n"
    ms = dm.python_mutants("scripts/ledger.py", src, {2, 5, 6})   # ledger.py is GATED
    assert {m.line for m in ms} == {5, 6}
    assert {m.line for m in dm.python_mutants("scripts/other.py", src, {2, 5, 6})} == {2, 5, 6}


def _git(root: Path, *a):
    return subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "-C", str(root), *a],
                          check=True, capture_output=True, text=True).stdout.strip()


def test_the_added_lines_are_the_tooling_ones_and_a_deletion_adds_none(tmp_path):
    _git(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / "scripts").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "scripts/a.py").write_text("x = 1\ny = 2\nz = 3\n")
    (tmp_path / "scripts/run.sh").write_text("#!/bin/sh\necho a\n")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "base")
    base = _git(tmp_path, "rev-parse", "HEAD")
    (tmp_path / "scripts/a.py").write_text("x = 1\nz = 3\nw = 4\n")       # y deleted, w added
    (tmp_path / "scripts/run.sh").write_text("#!/bin/sh\necho a\nexit 1\n")
    (tmp_path / "scripts/notes.txt").write_text("no shebang\n")           # not code
    (tmp_path / "scripts/tests_like.py").write_text("q = 1\n")
    (tmp_path / "tests/test_a.py").write_text("t = 1\n")                  # tests: never
    (tmp_path / "README.md").write_text("x\n")                             # out of scope
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "work")
    assert dm.added_lines(base, tmp_path) == {"scripts/a.py": {3}, "scripts/run.sh": {3},
                                              "scripts/tests_like.py": {1}}
    assert dm.run(_git(tmp_path, "rev-parse", "HEAD"), tmp_path) == 0   # nothing added: says so


def _fake_run(monkeypatch, tmp_path, src: str, verdict, equiv: dict | None = None):
    """run() on a one-file diff with worktrees and pytest faked: verdict(mutant_source) is the
    pytest exit for a mutant; HEAD passes."""
    root = tmp_path / "root"
    (root / "scripts").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "scripts/x.py").write_text(src)
    (root / "tests/test_x.py").write_text("import scripts.x\n")
    if equiv is not None:
        (root / "docs/mutation").mkdir(parents=True)
        (root / dm.EQUIV).write_text(json.dumps(equiv))
    monkeypatch.setattr(dm, "added_lines", lambda base, r: {"scripts/x.py": {1}})
    dm.tests_for.cache_clear()
    dm._tests.cache_clear()

    @contextmanager
    def wt():
        w = tmp_path / f"wt{len(list(tmp_path.glob('wt*')))}"
        (w / "scripts").mkdir(parents=True)
        (w / "scripts/x.py").write_text(src)
        yield w
    monkeypatch.setattr(dm, "worktree", wt)
    monkeypatch.setattr(dm, "free_gb", lambda: 100.0)
    monkeypatch.setattr(dm, "worktree_need_gb", lambda: 4.0)

    def fake(w, tests, timeout):
        got = 0 if (w / "scripts/x.py").read_text() == src else verdict(
            (w / "scripts/x.py").read_text())
        code, out = got if isinstance(got, tuple) else (got, "")
        return code, 0.1, out
    monkeypatch.setattr(dm, "_pytest", fake)
    return root


def test_a_survivor_fails_the_run_and_an_equivalent_named_with_its_reason_passes(
        monkeypatch, tmp_path, capsys):
    src = "A = [1, 2]\n"
    root = _fake_run(monkeypatch, tmp_path, src, lambda s: 0 if "[2]" in s else 1)
    assert dm.run("base", root, workers=2) == 1
    out = capsys.readouterr().out
    key = json.dumps(["scripts/x.py", "A = [1, 2]", "drop-elt", "1"])
    assert f"SURVIVED  {key}" in out and "killed 1, survived 1" in out, out
    # the kill is recorded; the survivor is not; --check reads the record and names the survivor
    killed = json.dumps(["scripts/x.py", "A = [1, 2]", "drop-elt", "2"])
    assert json.loads((root / dm.RECORD).read_text()) == [killed]
    assert dm.check("base", root) == 1
    assert f"UNRECORDED  {key}" in capsys.readouterr().out
    root2 = _fake_run(monkeypatch, tmp_path / "b", src, lambda s: 0 if "[2]" in s else 1,
                      {key: "only the count is read"})
    assert dm.run("base", root2, workers=2) == 0
    assert dm.check("base", root2) == 0 and "each killed or named" in capsys.readouterr().out
    ran = []
    monkeypatch.setattr(dm, "_pytest", lambda *a: ran.append(a) or (1, 0.1, ""))
    assert dm.run("base", root2, workers=2) == 0 and ran == []   # recorded: nothing runs again


def test_an_orphan_equivalent_an_untested_file_and_a_red_head_fail(monkeypatch, tmp_path, capsys):
    src = "A = [1, 2]\n"
    gone = json.dumps(["scripts/x.py", "B = 3", "drop-elt", "3"])
    root = _fake_run(monkeypatch, tmp_path, src, lambda s: 1, {gone: "its line went"})
    assert dm.run("base", root, workers=1) == 1
    assert "ORPHAN" in capsys.readouterr().out
    root2 = _fake_run(monkeypatch, tmp_path / "b", src, lambda s: 1)
    (root2 / "tests/test_x.py").unlink()
    dm._tests.cache_clear()
    dm.tests_for.cache_clear()
    assert dm.run("base", root2, workers=1) == 1
    assert "UNTESTED" in capsys.readouterr().out
    root3 = _fake_run(monkeypatch, tmp_path / "c", src, lambda s: 1)
    monkeypatch.setattr(dm, "_pytest", lambda w, t, timeout: (
        1, 0.1, "..F\nFAILED tests/test_x.py::t - boom\n1 failed"))   # red on HEAD
    assert dm.run("base", root3, workers=1) == 2
    out = capsys.readouterr().out
    assert "fail on HEAD" in out and "FAILED tests/test_x.py::t - boom" in out, out


def test_a_full_disk_is_never_a_kill_and_stops_the_run(monkeypatch, tmp_path, capsys):
    """P58-67 rec 4: a mutant's tests failing on 'No space left on device' read KILLED."""
    src = "A = [1, 2]\n"
    root = _fake_run(monkeypatch, tmp_path, src, lambda s: (1, f"OSError: [Errno 28] {dm.DISK_FULL}"))
    frees = iter([100.0, 100.0, 100.0, 100.0, 5.0])   # workers, banner, 2 watches, then short
    monkeypatch.setattr(dm, "free_gb", lambda: next(frees, 5.0))
    assert dm.run("base", root, workers=1) == 2
    out = capsys.readouterr().out
    assert "DISK" in out and "the disk ran short" in out and "killed" not in out.split("\n")[-2], out
    # the words with the disk free: a test printing them as data (PR #73's record run stopped on
    # its own tests at 46 GB free); the verdict stands
    root2 = _fake_run(monkeypatch, tmp_path / "b", src, lambda s: (1, f"assert '{dm.DISK_FULL}'"))
    assert dm.run("base", root2, workers=1) == 0
    assert "disk ran short" not in capsys.readouterr().out


def test_the_disk_is_watched_between_mutants_and_sizes_the_workers(monkeypatch, tmp_path, capsys):
    src = "A = [1, 2]\n"
    root = _fake_run(monkeypatch, tmp_path, src, lambda s: 1)
    frees = iter([100.0, 100.0, 1.0])   # workers, the banner, then short before the first mutant
    monkeypatch.setattr(dm, "free_gb", lambda: next(frees, 1.0))
    assert dm.run("base", root, workers=1) == 2
    assert "the disk ran short" in capsys.readouterr().out
    monkeypatch.setattr(dm, "worktree_need_gb", lambda: 4.0)
    assert dm.workers_for(14.0, 4) == 3 and dm.workers_for(100.0, 16) == 8
    assert dm.workers_for(3.0, 8) == 0
    root2 = _fake_run(monkeypatch, tmp_path / "b", src, lambda s: 1)
    monkeypatch.setattr(dm, "free_gb", lambda: 3.0)
    assert dm.run("base", root2) == 2 and "free space first" in capsys.readouterr().out


def test_pytest_in_a_worktree_keeps_its_temp_files_beside_it(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setattr(dm.subprocess, "run", lambda cmd, **kw: seen.update(cmd=cmd, **kw) or
                        dm.subprocess.CompletedProcess(cmd, 0, "", ""))
    wt = tmp_path / "mut"
    wt.mkdir()
    dm._pytest(wt, ["tests/test_x.py"], 5)
    assert seen["env"]["PYTEST_DEBUG_TEMPROOT"] == str(tmp_path / "tmp")
    # TMPDIR is the machine's: a longer one put forkserver's socket past AF_UNIX's 104 chars
    assert seen["env"].get("TMPDIR") == dm.os.environ.get("TMPDIR")
    assert f"--basetemp={tmp_path / 'tmp' / 'pt'}" in seen["cmd"]


def test_a_function_no_test_names_gets_every_importer_and_a_script_test_is_its_own(tmp_path):
    """PR #73's first run: 16 lines of mutation.py's `_plant_run` (reached only through
    `plants()`) read UNTESTED, and `tests/test_mutation_script.py` was never mutation.py's own."""
    (tmp_path / "scripts").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "scripts/m.py").write_text("def _inner():\n    return 1\n\n\ndef outer():\n"
                                          "    return _inner()\n")
    (tmp_path / "tests/test_m_script.py").write_text("from scripts.m import outer\n")
    (tmp_path / "tests/test_other.py").write_text("from scripts.m import outer\nouter()\n")
    (tmp_path / "tests/test_none.py").write_text("import json\n")
    dm._tests.cache_clear()
    dm.tests_for.cache_clear()
    assert dm.tests_for("scripts/m.py", tmp_path, 2) == ["tests/test_m_script.py",
                                                         "tests/test_other.py"]
    assert dm.tests_for("scripts/m.py", tmp_path, 6)[0] == "tests/test_m_script.py"


def test_past_the_cap_a_run_records_its_part_and_the_next_run_the_rest(monkeypatch, tmp_path,
                                                                        capsys):
    """602 mutants in diff_mutants.py alone: a run takes CAP, never a sample, and resumes."""
    monkeypatch.setattr(dm, "CAP", 4)
    root = _fake_run(monkeypatch, tmp_path, "A = [1, 2, 3, 4, 5, 6]\n", lambda s: 1)
    assert dm.run("base", root, workers=1) == 1
    assert "2 mutants left past this run's 4: run it again" in capsys.readouterr().out
    assert len(json.loads((root / dm.RECORD).read_text())) == 4 and dm.check("base", root) == 1
    assert dm.run("base", root, workers=1) == 0
    assert len(json.loads((root / dm.RECORD).read_text())) == 6 and dm.check("base", root) == 0


def test_two_mutants_with_one_key_get_distinct_keys_and_a_key_survives_a_move(tmp_path):
    src = "A = [1, 1]\n"
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/x.py").write_text(src)
    ms = dm.python_mutants("scripts/x.py", src, {1})
    assert [m.key(src) for m in ms][0] == [m.key(src) for m in ms][1]   # the same token twice
    assert sorted(dm.keyed(ms, tmp_path)) == sorted([
        json.dumps(["scripts/x.py", "A = [1, 1]", "drop-elt", "1"]),
        json.dumps(["scripts/x.py", "A = [1, 1]", "drop-elt", "1#2"])])
    moved = dm.python_mutants("scripts/x.py", "\n\n" + src, {3})   # no line number in the key
    assert {m.key("\n\n" + src) for m in moved} == {m.key(src) for m in ms}
