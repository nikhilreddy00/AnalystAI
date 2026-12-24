"""scripts/diff_mutants.py: mutants on the lines a branch adds to the tooling (retro 1b-3d-2,
P58-136 recurrence 5: the post-green audit's 11 of 11 holdouts survived in lines no generated
check read). Each operator on a fixed line, what is never mutated, the run's verdicts and its
content-addressed keys (PR #73's audit: a key of one line's text passed code no run had seen)."""
import json
import os
import subprocess
import time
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
    assert all(dm._parses(m.source) for m in ms)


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


def test_the_join_keeps_its_operator_the_main_guard_is_never_true_on_import_and_the_helpers():
    ms = dm.python_mutants("scripts/x.py", "A = a and b and c\n", {1})
    assert sorted(m.source for m in ms if m.op == "drop-conj") == [
        "A = (a) and (b)\n", "A = (a) and (c)\n", "A = (b) and (c)\n"]
    assert sorted(m.source for m in dm.python_mutants("scripts/x.py", "A = (1, 2, 3)\n", {1})) == [
        "A = ((1), (2))\n", "A = ((1), (3))\n", "A = ((2), (3))\n"]   # a comma only for one
    # True and `!=` exit on import (pytest's INTERNALERROR: no verdict); False is the script's
    src = "def main():\n    return 0\n\n\nif __name__ == '__main__':\n    main()\n"
    assert {(m.op, m.token) for m in dm.python_mutants("scripts/x.py", src, {5})} == {
        ("cond", "__name__ == '__main__'=False"), ("str", "'__main__'->''")}
    with __import__("pytest").raises(ValueError):
        dm._seg("x", dm.ast.Name("x"))   # a node with no position has no source
    assert dm._seg("[*a, b]", (e := dm.ast.parse("[*a, b]").body[0].value.elts)[0]) == "*a"
    assert dm._seg("[*a, b]", e[1]) == "(b)"
    with __import__("pytest").raises(ValueError):
        dm._top(dm.ast.parse("A = 1\n"), 9)


def test_a_node_with_no_source_has_no_mutant(monkeypatch):
    monkeypatch.setattr(dm.ast, "get_source_segment", lambda text, n: None)
    assert dm.python_mutants("scripts/x.py", "if x:\n    pass\n", {1}) == []


def test_a_gated_files_mutmut_functions_are_left_to_mutmut_its_main_is_not():
    src = "def g(a):\n    return a + 1\n\n\nif __name__ == '__main__':\n    print(g(1))\n"
    ms = dm.python_mutants("scripts/ledger.py", src, {2, 5, 6})   # ledger.py is GATED
    assert {m.line for m in ms} == {5, 6}
    assert {m.line for m in dm.python_mutants("scripts/other.py", src, {2, 5, 6})} == {2, 5, 6}


def _git(root: Path, *a):
    return subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "-C", str(root), *a],
                          check=True, capture_output=True, text=True).stdout.strip()


def _commit(root: Path, files: dict | None = None) -> str:
    """Write (None: delete) and commit files; the new HEAD's sha."""
    for f, text in (files or {}).items():
        p = root / f
        if text is None:
            p.unlink()
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "c", "--allow-empty")
    return _git(root, "rev-parse", "HEAD")


def _repo(root: Path, files: dict[str, str]) -> tuple[str, str]:
    """A repo with an empty base commit, then files: (base, rev)."""
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-q", "-b", "main")
    base = _commit(root)
    return base, _commit(root, files)


def _keys(root: Path, base: str, rev: str) -> dict[str, str]:
    """label -> key, for the diff's mutants."""
    return {json.loads(k)[3]: k for k in dm.keyed(dm.mutants(base, root, rev), root, rev)}


def _fake_run(monkeypatch, tmp_path, src: str, verdict, equiv: dict | None = None):
    """(root, base, rev): scripts/x.py = src added on a real repo, worktrees real, pytest faked:
    verdict(mutant_source) is its exit (1 prints a FAILED line), or (exit, output); HEAD passes."""
    root = tmp_path / "root"
    files = {"scripts/x.py": src, "tests/test_x.py": "import scripts.x\n"}
    if equiv is not None:
        files[dm.EQUIV] = json.dumps(equiv)
    base, rev = _repo(root, files)
    n = [0]

    @contextmanager
    def wt(ref="HEAD"):
        n[0] += 1
        w = tmp_path / f"wt{n[0]}" / "w"
        _git(root, "worktree", "add", "-q", "--detach", str(w), ref)
        yield w
    monkeypatch.setattr(dm, "worktree", wt)
    monkeypatch.setattr(dm, "free_gb", lambda: 100.0)
    monkeypatch.setattr(dm, "worktree_need_gb", lambda: 4.0)

    def fake(w, tests, timeout):
        now = (w / "scripts/x.py").read_text()
        got = 0 if now == src else verdict(now)
        code, out = got if isinstance(got, tuple) else (
            got, "FAILED tests/test_x.py::t - x\n" if got == 1 else "")
        return code, 0.1, out
    monkeypatch.setattr(dm, "_pytest", fake)
    return root, base, rev


def test_a_survivor_fails_the_run_and_an_equivalent_named_with_its_reason_passes(
        monkeypatch, tmp_path, capsys):
    src = "A = [1, 2]\n"
    root, base, rev = _fake_run(monkeypatch, tmp_path, src, lambda s: 0 if "[(2)]" in s else 1)
    keys = _keys(root, base, rev)
    survivor, killed = keys["A = [1, 2] | drop-elt 1"], keys["A = [1, 2] | drop-elt 2"]
    assert dm.run(base, root, rev, workers=2) == 1
    out = capsys.readouterr().out
    assert f"SURVIVED  {survivor}" in out and "killed 1, survived 1" in out, out
    assert out.startswith("diff_mutants: 2 mutants on 2 worktrees (100.0 GB free)\n"), out
    # the kill is recorded; the survivor is not; --check reads HEAD's record and names it
    assert json.loads((root / dm.RECORD).read_text()) == [killed]
    assert dm.check(base, root, rev) == 1   # the record isn't committed: HEAD's has none
    assert capsys.readouterr().out.count("UNRECORDED  ") == 2
    rev = _commit(root)
    assert dm.check(base, root, rev) == 1
    assert f"UNRECORDED  {survivor}" in capsys.readouterr().out
    root2, base2, rev2 = _fake_run(monkeypatch, tmp_path / "b", src,
                                   lambda s: 0 if "[(2)]" in s else 1, {survivor: "why"})
    assert dm.run(base2, root2, rev2, workers=2) == 0
    rev2 = _commit(root2)
    assert dm.check(base2, root2, rev2) == 0 and "each killed or named" in capsys.readouterr().out
    ran = []
    monkeypatch.setattr(dm, "_pytest", lambda *a: ran.append(a) or (1, 0.1, ""))
    assert dm.run(base2, root2, rev2, workers=2) == 0 and ran == []   # recorded: none runs again
    assert capsys.readouterr().out == "diff_mutants: 2 mutants, each killed or named\n"


def test_an_orphan_equivalent_an_untested_file_and_a_red_head_fail(monkeypatch, tmp_path, capsys):
    src = "A = [1, 2]\n"
    gone = json.dumps(["scripts/x.py", "000000000000", "000000000000", "B = 3 | drop-elt 3"])
    root, base, rev = _fake_run(monkeypatch, tmp_path, src, lambda s: 1, {gone: "its line went"})
    assert dm.run(base, root, rev, workers=1) == 1
    assert f"ORPHAN  {gone}: its scope changed" in capsys.readouterr().out
    root2, base2, _ = _fake_run(monkeypatch, tmp_path / "b", src, lambda s: 1)
    rev2 = _commit(root2, {"tests/test_x.py": None})
    assert dm.run(base2, root2, rev2, workers=1) == 1
    assert "UNTESTED" in capsys.readouterr().out
    root3, base3, rev3 = _fake_run(monkeypatch, tmp_path / "c", src, lambda s: 1)
    monkeypatch.setattr(dm, "_pytest", lambda w, t, timeout: (
        1, 0.1, "..F\nFAILED tests/test_x.py::t - boom\n1 failed"))   # red on HEAD
    assert dm.run(base3, root3, rev3, workers=1) == 2
    out = capsys.readouterr().out
    assert "fail on HEAD" in out and "FAILED tests/test_x.py::t - boom" in out, out


def test_only_a_failed_test_or_a_timeout_is_a_kill():
    """PR #73's audit: a signal, a usage error, an internal error read KILLED."""
    failed = "..F\nFAILED tests/test_x.py::t - boom\n"
    assert dm.verdict(1, failed) == "KILLED" and dm.verdict(2, "ERROR tests/a.py\n") == "KILLED"
    assert dm.verdict(-1, "") == "KILLED" and dm.verdict(0, failed) == "SURVIVED"
    for code, out in ((1, "no test line\n"), (3, failed), (4, failed), (5, ""), (-9, failed),
                      (2, "interrupted\n")):
        assert dm.verdict(code, out) == "ERROR", (code, out)


def test_a_full_disk_is_never_a_kill_and_stops_the_run(monkeypatch, tmp_path, capsys):
    """P58-67 rec 4: a mutant's tests failing on 'No space left on device' read KILLED."""
    src = "A = [1, 2]\n"
    ran = []
    root, base, rev = _fake_run(monkeypatch, tmp_path, src, lambda s: ran.append(s) or (
        1, f"FAILED t - OSError: [Errno 28] {dm.DISK_FULL}"))
    monkeypatch.setattr(dm, "free_gb", lambda: 1.0 if ran else 100.0)   # short once a mutant ran
    assert dm.run(base, root, rev, workers=1) == 2
    out = capsys.readouterr().out
    assert "DISK  " in out and "the disk ran short" in out and not (root / dm.RECORD).exists()
    # the words with the disk free: once more, then a test's data (this file's own tests print
    # them; PR #73's record run stopped on them at 46 GB free); the verdict stands
    ran = []
    root2, base2, rev2 = _fake_run(monkeypatch, tmp_path / "b", src, lambda s: ran.append(s) or (
        1, f"FAILED t - assert '{dm.DISK_FULL}'"))
    monkeypatch.setattr(dm, "free_gb", lambda: 4.0)   # exactly one worktree's need: free
    assert dm.run(base2, root2, rev2, workers=1) == 0
    assert len(ran) == 4 and "disk ran short" not in capsys.readouterr().out   # 2 mutants, twice


def test_the_disk_floor_holds_at_its_edge_and_sizes_the_workers(monkeypatch, tmp_path, capsys):
    src = "A = [1, 2]\n"
    once = []
    root, base, rev = _fake_run(monkeypatch, tmp_path, src, lambda s: once.append(s) or 1)
    monkeypatch.setattr(dm, "free_gb", lambda: 4.0)   # exactly one worktree's need: runs
    assert dm.run(base, root, rev, workers=1) == 0 and len(once) == 2   # no words: no rerun
    once = []
    root, base, rev = _fake_run(monkeypatch, tmp_path / "p", src, lambda s: once.append(s) or (
        0, f"1 passed; {dm.DISK_FULL}"))   # a pass that prints the words: no rerun either
    assert dm.run(base, root, rev, workers=1) == 1 and len(once) == 2
    ran = []
    root, base, rev = _fake_run(monkeypatch, tmp_path / "b", src, lambda s: ran.append(s) or 1)
    monkeypatch.setattr(dm, "free_gb", lambda: 3.9)   # under it: stops before the first mutant
    assert dm.run(base, root, rev, workers=1) == 2 and ran == []
    assert "the disk ran short" in capsys.readouterr().out
    assert dm.workers_for(14.0, 4) == 3 and dm.workers_for(100.0, 16) == 8
    assert dm.workers_for(3.0, 8) == 0
    root, base, rev = _fake_run(monkeypatch, tmp_path / "c", src, lambda s: 1)
    monkeypatch.setattr(dm, "free_gb", lambda: 3.0)
    assert dm.run(base, root, rev) == 2 and "free space first" in capsys.readouterr().out


def test_pytest_runs_in_its_worktree_and_a_timeout_kills_its_whole_group(tmp_path, monkeypatch):
    """PR #73's audit: a timed-out pytest's grandchildren went on writing in a reused worktree."""
    wt = tmp_path / "mut"
    (wt / "tests").mkdir(parents=True)
    (wt / "tests/test_env.py").write_text(
        "import os\n\n\ndef test_env():\n    assert os.environ['PYTEST_DEBUG_TEMPROOT'] == "
        f"{str(tmp_path / 'tmp')!r}\n")
    pid = tmp_path / "pid"
    (wt / "tests/test_hang.py").write_text(
        "import subprocess\nimport time\n\n\ndef test_hang():\n"
        "    p = subprocess.Popen(['sleep', '60'])\n"
        f"    open({str(pid)!r}, 'w').write(str(p.pid))\n    time.sleep(60)\n")
    code, _, out = dm._pytest(wt, ["tests/test_env.py"], 60)
    assert code == 0, out
    made, real = [], dm.subprocess.Popen
    monkeypatch.setattr(dm.subprocess, "Popen", lambda *a, **kw: made.append(real(*a, **kw)) or
                        made[-1])
    code, secs, _ = dm._pytest(wt, ["tests/test_hang.py"], 3)
    assert code == -1 and secs < 20 and made[0].returncode is not None   # reaped, no zombie
    for _ in range(50):
        try:
            os.kill(int(pid.read_text()), 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        raise AssertionError("the grandchild outlived its timed-out pytest")


def test_a_reset_leaves_the_worktree_as_its_commit(tmp_path, capfd):
    root = tmp_path / "root"
    _, rev = _repo(root, {"scripts/x.py": "A = 1\n", ".gitignore": "__pycache__/\n"})
    wt = tmp_path / "w"
    _git(root, "worktree", "add", "-q", "--detach", str(wt), rev)
    (wt / "scripts/x.py").write_text("A = 2\n")
    _git(wt, "commit", "-qam", "a test committed")
    (wt / "left.txt").write_text("a test's\n")
    (wt / "scripts/__pycache__").mkdir()
    (wt / "scripts/__pycache__/x.pyc").write_text("stale")   # a same-size mutant would reuse it
    capfd.readouterr()
    dm.reset(wt, rev)
    assert capfd.readouterr() == ("", "")   # each mutant's: quiet in the run's output
    assert _git(wt, "rev-parse", "HEAD") == rev and (wt / "scripts/x.py").read_text() == "A = 1\n"
    assert not (wt / "left.txt").exists() and not (wt / "scripts/__pycache__").exists()


def test_a_function_no_test_names_gets_every_importer_and_a_script_test_is_its_own(tmp_path):
    """PR #73's first run: 16 lines of mutation.py's `_plant_run` (reached only through
    `plants()`) read UNTESTED, and `tests/test_mutation_script.py` was never mutation.py's own."""
    _, rev = _repo(tmp_path, {
        "scripts/m.py": "def _inner():\n    return 1\n\n\ndef outer():\n    return _inner()\n",
        "tests/test_m_script.py": "from scripts.m import outer\n",
        "tests/test_other.py": "from scripts.m import outer\nouter()\n",
        "tests/test_none.py": "import json\n"})
    assert dm.tests_for("scripts/m.py", tmp_path, 2, rev) == ["tests/test_m_script.py",
                                                              "tests/test_other.py"]
    assert dm.tests_for("scripts/m.py", tmp_path, 6, rev)[0] == "tests/test_m_script.py"


def test_past_the_cap_a_run_records_its_part_and_the_next_run_the_rest(monkeypatch, tmp_path,
                                                                        capsys):
    """602 mutants in diff_mutants.py alone: a run takes CAP, never a sample, and resumes."""
    monkeypatch.setattr(dm, "CAP", 4)
    root, base, rev = _fake_run(monkeypatch, tmp_path, "A = [1, 2, 3, 4, 5, 6]\n", lambda s: 1)
    assert dm.run(base, root, rev, workers=1) == 1
    assert "2 mutants left past this run's 4: run it again" in capsys.readouterr().out
    assert len(json.loads((root / dm.RECORD).read_text())) == 4
    assert dm.check(base, root, _commit(root)) == 1
    assert dm.run(base, root, _commit(root), workers=1) == 0
    assert len(json.loads((root / dm.RECORD).read_text())) == 6
    assert dm.check(base, root, _commit(root)) == 0


def _key(src: str, line: int, tmp: Path) -> set[str]:
    _, rev = _repo(tmp, {"scripts/x.py": src})
    return set(dm.keyed(dm.python_mutants("scripts/x.py", src, {line}), tmp, rev))


def test_a_key_is_its_scopes_text_one_text_one_key_wherever_it_moves(tmp_path):
    """PR #73's audit: a key of the first line's text passed a second line's edit, a copied
    `return 2`, and a second identical statement unrun; `#n` hung on the run's composition."""
    ks = _key("A = [1, 1]\n", 1, tmp_path / "a")
    assert len(ks) == 1   # the same text from either element: one mutant
    assert _key("\n\nA = [1, 1]\n", 3, tmp_path / "b") == ks   # no line number in the key
    assert _key("X = (1 or\n     2)\n", 1, tmp_path / "c").isdisjoint(
        _key("X = (1 or\n     3)\n", 1, tmp_path / "d"))   # its second line edited
    f = "def f(a):\n    if a:\n        return 2\n    return 1\n"
    g = "\n\ndef g(a):\n    if a:\n        return 2\n    return 3\n"
    assert _key(f, 3, tmp_path / "e").isdisjoint(_key(f + g, 7, tmp_path / "f"))   # a copy
    assert _key(f, 3, tmp_path / "e2") == _key(f + g, 3, tmp_path / "f2")   # the original stands
    # a second identical top-level statement: each copy keyed on its whole file
    one = "def f(a):\n    return a or 1\n"
    dup = one + "\n\n" + one
    first, second = _key(dup, 2, tmp_path / "g"), _key(dup, 6, tmp_path / "h")
    assert first.isdisjoint(second) and first.isdisjoint(_key(one, 2, tmp_path / "i"))


def test_a_shell_files_scope_is_the_whole_file(tmp_path):
    sh = "#!/bin/sh\nrun a\nrun b\n"
    base, rev = _repo(tmp_path, {"scripts/run.sh": sh})
    keys = list(dm.keyed(dm.mutants(base, tmp_path, rev), tmp_path, rev))
    assert {json.loads(k)[1] for k in keys} == {dm._sha(sh)} and len(keys) == 3
    assert dm.orphans(keys, tmp_path, rev) == []
    rev2 = _commit(tmp_path, {"scripts/run.sh": sh + "run c\n"})   # any edit: every key re-earned
    assert dm.orphans(keys, tmp_path, rev2) == keys
