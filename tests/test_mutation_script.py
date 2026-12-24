"""scripts/mutation.py turns mutmut's per-file .meta results into a score per function."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.mutation import (GATED, ROOT, check, function_hashes, functions_touching,
                              mutant_lines, naming, outside_source_paths, plant, plant_verdict,
                              planted, progress, record_split, record_tests, recorded, rerun,
                              runnable, scores, uncommitted,
                              undefined, unnamed, unreached, without_spinner)


def test_mutants_are_scored_per_function_and_an_untested_mutant_is_not_killed():
    meta = {"exit_code_by_key": {
        "domain_pack.x_spell_window__mutmut_1": 1,      # killed
        "domain_pack.x_spell_window__mutmut_2": 3,      # killed
        "domain_pack.x_spell_window__mutmut_3": 0,      # survived
        "domain_pack.x_spell_window__mutmut_4": 33,     # no test reached it: not killed
        "domain_pack.x_spell_window__mutmut_5": 36,     # timeout: reported apart
        "domain_pack.spell.x_cohort_start__mutmut_1": 1,
        "domain_pack.xǁPackǁkpi__mutmut_1": 0,
        "domain_pack.x_other__mutmut_1": None,          # not checked (another function's run)
    }}
    got = scores([meta])
    assert got["spell_window"] == {"killed": 2, "survived": 1, "no_tests": 1, "timeout": 1,
                                   "score": 0.5}
    assert got["cohort_start"]["score"] == 1.0
    assert got["Pack.kpi"]["score"] == 0.0
    assert "other" not in got


def test_a_change_names_the_function_or_method_it_is_in_never_its_neighbours():
    src = '''import x

def a():
    return 1


@decorator
def b():
    def inner():
        return 2
    return inner


class Pack:
    def kpi(self):
        return 3
'''
    assert functions_touching(src, {4}) == ["a"]
    assert functions_touching(src, {7}, every=True) == ["b"]    # the decorator line is b's
    assert functions_touching(src, {10}, every=True) == ["b"]   # a nested def belongs to b
    assert functions_touching(src, {10}) == []   # decorated: mutmut has no mutant of it
    assert functions_touching(src, {16}) == ["Pack.kpi"]
    assert functions_touching(src, {1, 5, 6}) == []       # imports and blank lines: nothing


def test_only_mutants_on_changed_lines_are_run():
    """The gate judges changed lines only (ROADMAP 5.7b-2 step 9), so --lines runs only the
    mutants whose copy differs from the function's unmutated copy on a changed line: a
    mutant's line is the def's line in the source plus its first differing line."""
    source = "import x\n\n\ndef f(a):\n    b = a + 1\n    return b * 2\n\n\nclass P:\n    def k(self):\n        return 3\n"
    mutated = ("def x_f__mutmut_orig(a):\n    b = a + 1\n    return b * 2\n"
               "def x_f__mutmut_1(a):\n    b = a - 1\n    return b * 2\n"
               "def x_f__mutmut_2(a):\n    b = a + 1\n    return b / 2\n"
               "class P:\n    def xǁPǁk__mutmut_orig(self):\n        return 3\n"
               "    def xǁPǁk__mutmut_1(self):\n        return 4\n")
    assert mutant_lines(mutated, source) == {
        "x_f__mutmut_1": (5, "b = a + 1", "b = a - 1"),
        "x_f__mutmut_2": (6, "return b * 2", "return b / 2"),
        "xǁPǁk__mutmut_1": (11, "return 3", "return 4")}


def test_a_run_refuses_files_that_differ_from_head(tmp_path):
    """The worktree is HEAD (retro 5.7b-2a: two plants ran without their new tests), so a
    changed or untracked file the run reads is refused, never silently left out."""
    def git(*a):
        subprocess.run(["git", "-C", str(tmp_path), *a], check=True, capture_output=True)
    git("init", "-q")
    (tmp_path / "a.py").write_text("x = 1\n")
    (tmp_path / "c.py").write_text("y = 1\n")
    git("add", ".")
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "c")
    assert uncommitted(["a.py", "c.py::test_x"], tmp_path) == []
    (tmp_path / "a.py").write_text("x = 2\n")
    (tmp_path / "b.py").write_text("")
    assert uncommitted(["a.py", "b.py", "c.py::test_x"], tmp_path) == ["a.py", "b.py"]


def test_a_function_no_selected_test_reaches_is_found_before_any_mutant_runs(tmp_path):
    """Retro 5.7b-2b: a narrow --tests list showed check_segment_value as 35 no_tests only after
    hours of mutants. mutmut's stats (which tests reach each function) exist before any mutant
    runs; a function with none is refused, with the test files that name it."""
    stats = {"tests_by_mangled_function_name": {
        "evals.scoring.x_false_findings": ["tests/test_eval_scorer.py::test_a"],
        "evals.scoring.x_check_segment_value": [],
        "domain_pack.xǁPackǁkpi": ["tests/test_pack.py::test_k"]}}
    assert unreached(stats, ["false_findings", "check_segment_value", "Pack.kpi", "handle_kpi"]) \
        == ["check_segment_value", "handle_kpi"]
    subprocess.run(["git", "-C", str(tmp_path), "init", "-q"], check=True)
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_a.py").write_text("from x import check_segment_value\n")
    (tmp_path / "tests" / "test_b.py").write_text("check_segment_value_truth\n")   # another word
    subprocess.run(["git", "-C", str(tmp_path), "add", "."], check=True)
    assert naming("check_segment_value", tmp_path) == ["tests/test_a.py"]
    assert naming("Pack.kpi", tmp_path) == []


def test_the_source_guards_are_left_out_of_a_mutation_run():
    """Retro 5.7b-2b: tests/test_one_definition.py greps the sources, so mutmut's rewritten copies
    fail it before any mutant runs (gate 1 died on it). The run drops it, file or node id."""
    assert runnable(["tests/test_spell.py", "tests/test_one_definition.py",
                     "tests/test_one_definition.py::test_x", "tests/test_saas.py::test_y"]) \
        == ["tests/test_spell.py", "tests/test_saas.py::test_y"]


def test_a_plant_is_caught_only_by_tests_that_pass_without_it():
    """Retro 5.7b-2c: a test red on its own (asyncio.run on a cold cache) read as 'caught'."""
    assert plant_verdict(0, 1) == ("caught", 0)
    assert plant_verdict(0, 0)[1] == 1
    assert plant_verdict(1, 1)[1] == 2 and "without the plant" in plant_verdict(1, 1)[0]
    assert plant_verdict(0, 5)[1] == 2   # pytest selected nothing


def test_a_plant_whose_tests_all_skip_is_an_error_not_missed():
    """1b-3b-2-4 retro: in the Linux image (no jq) the hook's tests skipped, pytest exited 0 with
    and without the plant, and the plant read MISSED. Nothing ran, so it proves nothing."""
    word, code = plant_verdict(0, 0, clean_out="3 skipped in 0.10s\n")
    assert code == 2 and "skipped" in word
    assert plant_verdict(0, 1, clean_out="2 passed, 1 skipped in 0.1s\n") == ("caught", 0)
    assert plant_verdict(0, 0, clean_out="1 passed in 0.1s\n")[1] == 1


def test_a_plant_refuses_tests_the_gate_never_runs(capsys):
    """Retro 5.7b-2c: a kill planted against test_one_definition.py said 'caught', and the gate,
    which leaves that file out, still found the survivor."""
    assert plant("domain_pack/story.py", "x", "y", ["tests/test_one_definition.py"], None) == 2
    assert "no --tests the gate runs" in capsys.readouterr().out


def test_status_says_how_many_of_the_runs_mutants_are_done():
    """Retro 5.7b-2c: 'how long is left?' took five calls; mutmut's own count is every mutant."""
    got = {"f": {"killed": 3, "survived": 1, "no_tests": 0, "timeout": 1, "score": 0.75},
           "g": {"killed": 2, "survived": 0, "no_tests": 1, "timeout": 0, "score": 0.67}}
    assert progress(got, 40) == "done 8 of 40, 2 not killed"
    assert progress(got, None) == "done 8, 2 not killed"


def test_a_logged_run_keeps_mutmuts_lines_but_not_its_spinner():
    raw = "⠋ Generating mutants⠙ Generating mutants\r    done in 69s\r⠦ 0/31562  🎉 0\r⠧ 1/31562\n🎉 a.x_f__mutmut_1\n"
    assert without_spinner(raw) == "    done in 69s\n🎉 a.x_f__mutmut_1"


def test_a_plant_must_match_exactly_once():
    assert planted("a = 1\nb = 2\n", "b = 2", "b = 3") == "a = 1\nb = 3\n"
    for text in ("a = 1\n", "b = 2\nb = 2\n"):
        with pytest.raises(ValueError, match="exactly 1"):   # a value: --plants goes on
            planted(text, "b = 2", "b = 3")


def _repo(tmp_path):
    """A git repo with the gate's layout: commit(files) writes, commits and returns the sha."""
    def git(*a):
        return subprocess.run(["git", "-C", str(tmp_path), *a], check=True, capture_output=True,
                              text=True).stdout.strip()

    def commit(files: dict[str, str]):
        for name, text in files.items():
            (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / name).write_text(text)
        git("add", ".")
        git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "c")
        return git("rev-parse", "HEAD")
    git("init", "-q")
    return commit


SPELL = "domain_pack/spell.py"
BASE = '''def f(a):
    return a + 1


def g():
    """Two."""
    return 2


class W:
    def m(self):
        return 3
'''


def _gate(entries: dict) -> dict[str, str]:
    return {"docs/mutation/gate.json": json.dumps(entries)}


def _keys(problems: list[str]) -> list[str]:
    return [p.split(": ", 1)[0] for p in problems]


def test_the_hash_is_the_functions_code_never_its_comments_docstring_or_place():
    """2a plan decision 15: a comment, a docstring or a function moved down the file needs no new
    mutation run; a changed expression or decorator does."""
    h = function_hashes(BASE)
    assert set(h) == {"f", "g", "W.m"}
    same = "# a comment\n\n\n" + BASE.replace('"""Two."""', '"""Two, said again."""') \
        .replace("return a + 1", "return a + 1   # why")
    assert function_hashes(same) == h
    assert function_hashes(BASE.replace("a + 1", "a + 2"))["f"] != h["f"]
    assert function_hashes(BASE.replace("return 3", "return 4"))["W.m"] != h["W.m"]
    # mutmut mutates no decorated function (a lone @staticmethod / @classmethod aside): it is
    # never in the gate, whose record a mutation run must be able to write
    assert "f" not in function_hashes(BASE.replace("def f", "@cache\ndef f"))
    assert "W.m" not in function_hashes(BASE.replace("    def m", "    @property\n    def m"))
    assert "W.m" in function_hashes(BASE.replace("    def m(self)", "    @staticmethod\n    def m()"))
    # retro 5.8c: a function mutmut finds nothing to mutate in (`return uuid.uuid4().hex`) got no
    # trampoline, so the record called it unreached after a 2 h baseline; mutmut decides, not a copy
    plain = "import uuid\n\ndef new_token() -> str:\n    return uuid.uuid4().hex\n"
    assert function_hashes(plain) == {}
    assert functions_touching(plain, {4}) == []


def test_the_gate_refuses_an_unrecorded_change_to_a_gated_function_and_passes_a_recorded_one(tmp_path):
    """ROADMAP 5.7b-2 step 9: the hook can't run mutmut (~13 s a mutant), so it refuses a push
    that changes a spell / ledger / pack-column / scorer function unless docs/mutation/gate.json
    holds that function's hash (written by --record after a clean gate)."""
    commit = _repo(tmp_path)
    base = commit({SPELL: BASE, "agents/x.py": "def y():\n    return 1\n"})
    assert check(base, tmp_path) == []
    changed = BASE.replace("a + 1", "a + 2")
    commit({SPELL: changed, "agents/x.py": "def y():\n    return 2\n"})   # agents: not gated
    assert _keys(check(base, tmp_path)) == [f"{SPELL}::f"]
    commit(_gate({f"{SPELL}::f": {"hash": function_hashes(changed)["f"], "equivalents": []}}))
    assert check(base, tmp_path) == []
    commit({SPELL: changed.replace('"""Two."""', '"""Two again."""') + "\n# end\n"})
    assert check(base, tmp_path) == []            # a docstring or a comment: no new run
    commit({SPELL: changed + "\n\ndef h():\n    return 5\n"})
    assert _keys(check(base, tmp_path)) == [f"{SPELL}::h"]   # a new function is a change
    commit({SPELL: changed.replace("a + 2", "a + 3")})
    assert _keys(check(base, tmp_path)) == [f"{SPELL}::f"]   # changed after its record


def test_the_gate_refuses_a_recorded_function_that_no_longer_exists(tmp_path):
    """A renamed or deleted function leaves its key behind: an orphan is refused, so gate.json
    names only functions that exist."""
    commit = _repo(tmp_path)
    base = commit({SPELL: BASE})
    renamed = BASE.replace("def f", "def f2")
    commit({SPELL: renamed,
            **_gate({f"{SPELL}::f2": {"hash": function_hashes(renamed)["f2"], "equivalents": []},
                     f"{SPELL}::f": {"hash": function_hashes(BASE)["f"], "equivalents": []}})})
    assert _keys(check(base, tmp_path)) == [f"{SPELL}::f"]


def test_the_gate_refuses_a_recorded_function_mutmut_no_longer_mutates(tmp_path):
    """Retro 1b-3d-2 (plan review): a function decorated after its record still "exists", so its
    hash claimed a clean gate mutmut can no longer measure, for ever (--record writes only what
    mutmut mutates). A changed file's keys must name functions mutmut mutates."""
    commit = _repo(tmp_path)
    base = commit({SPELL: BASE, **_gate({f"{SPELL}::f": {"hash": function_hashes(BASE)["f"],
                                                          "equivalents": []}})})
    assert check(base, tmp_path) == []
    decorated = BASE.replace("def f(a):", "@_runs_in_child\ndef f(a):")
    commit({SPELL: "def _runs_in_child(fn):\n    return fn\n\n\n" + decorated})
    assert [p for p in check(base, tmp_path) if "mutmut no longer mutates" in p] == [
        f"{SPELL}::f: in docs/mutation/gate.json, but mutmut no longer mutates it (decorated?): "
        "delete its key"]


def test_a_key_recorded_for_a_function_mutmut_skips_is_refused_when_only_the_gate_changed(tmp_path):
    """Review (1b-3d-2 env, silent-failure): the refusal ran only for a changed source file, so
    a key added later for a function decorated earlier passed: main held one (`_gate`, an
    @asynccontextmanager). A file whose own keys changed on the branch is asked too."""
    commit = _repo(tmp_path)
    decorated = "def _runs_in_child(fn):\n    return fn\n\n\n" + BASE.replace(
        "def f(a):", "@_runs_in_child\ndef f(a):")
    base = commit({SPELL: decorated})
    commit(_gate({f"{SPELL}::f": {"hash": function_hashes(decorated, every=True)["f"],
                                  "equivalents": []}}))
    assert [p for p in check(base, tmp_path) if "mutmut no longer mutates" in p] == [
        f"{SPELL}::f: in docs/mutation/gate.json, but mutmut no longer mutates it (decorated?): "
        "delete its key"]


def test_a_key_whose_value_changed_is_asked_and_an_equivalents_only_key_never_is(tmp_path):
    """Post-green audit (1b-3d-2 env): r7's test only added a key, so counting new keys alone
    passed; a key re-recorded with a new hash is asked too. A key with no hash claims no gate
    (equivalents for --lines), so it is never refused."""
    commit = _repo(tmp_path)
    decorated = "def _runs_in_child(fn):\n    return fn\n\n\n" + BASE.replace(
        "def f(a):", "@_runs_in_child\ndef f(a):")
    base = commit({SPELL: decorated,
                   **_gate({f"{SPELL}::f": {"hash": "0" * 16, "equivalents": []}})})
    commit(_gate({f"{SPELL}::f": {"hash": "1" * 16, "equivalents": []}}))
    assert [p for p in check(base, tmp_path) if "mutmut no longer mutates" in p] == [
        f"{SPELL}::f: in docs/mutation/gate.json, but mutmut no longer mutates it (decorated?): "
        "delete its key"]
    commit(_gate({f"{SPELL}::f": {"equivalents": [["x", "why"]]}}))
    assert not [p for p in check(base, tmp_path) if "mutmut no longer mutates" in p]


def test_a_file_outside_the_gate_holds_named_equivalents_but_no_orphan(tmp_path):
    """Retro 5.7b-2c: an equivalent in an agent file lived in prose only, so the --lines run
    failed on it. gate.json may name it; its function must still exist."""
    commit = _repo(tmp_path)
    eq = {"equivalents": [{"old": "a", "new": "b", "n": 1, "reason": "r"}]}
    base = commit({SPELL: BASE, "agents/x.py": "def y():\n    return 1\n",
                   **_gate({"agents/x.py::y": eq})})
    assert check(base, tmp_path) == []
    commit({"agents/x.py": "def z():\n    return 1\n"})
    assert _keys(check(base, tmp_path)) == ["agents/x.py::y"]


def test_a_survivor_is_unexplained_unless_named_as_often_as_it_is_left():
    """The one rule --record and the --lines exit share."""
    entry = {"equivalents": [{"old": "a", "new": "b", "n": 1, "reason": "r"}]}
    assert unnamed(entry, [("survived", "a", "b")]) == []
    assert len(unnamed(entry, [("survived", "a", "b")] * 2)) == 2
    assert unnamed(entry, [("no_tests", "a", "b")]) == [("no_tests", "a", "b")]
    assert unnamed({}, [("survived", "a", "b")]) == [("survived", "a", "b")]


def test_a_function_is_recorded_only_when_every_mutant_left_on_its_changed_lines_is_a_named_equivalent():
    """--record writes a hash only after a clean gate: each surviving mutant matches a named
    equivalent (its old and new line, as many times as it is named). A mutant no test reached,
    or one that timed out, is never an equivalent."""
    eq = [{"old": "x = a or b", "new": "x = a or None", "n": 1, "reason": "b is never read"}]
    gate = {"s.py::f": {"equivalents": eq}, "s.py::old": {"hash": "h0", "equivalents": []}}
    left = {"s.py::f": [("survived", "x = a or b", "x = a or None")], "s.py::g": []}
    new, unexplained = recorded(gate, {"s.py::f": "hf", "s.py::g": "hg"}, left)
    assert unexplained == {}
    assert new == {"s.py::f": {"hash": "hf", "equivalents": eq},
                   "s.py::g": {"hash": "hg", "equivalents": []},
                   "s.py::old": {"hash": "h0", "equivalents": []}}
    for bad in ([("survived", "x = a or b", "x = a or None")] * 2,
                [("no_tests", "x = a or b", "x = a or None")],
                [("timeout", "x = a or b", "x = a or None")],
                [("survived", "x = a or b", "x = b or b")]):
        new, unexplained = recorded(gate, {"s.py::f": "hf"}, {"s.py::f": bad})
        assert list(unexplained) == ["s.py::f"] and "hash" not in new["s.py::f"], bad


def test_the_gates_rerun_command_names_only_the_functions_it_refused():
    """Retro Domain 7: the hint said --changed-since main, which mutated 14 changed functions over
    16 test files (~75 min) where the gate refused 2 (~7 min when named)."""
    problems = [f"{SPELL}::f: changed since abc with no clean mutation gate recorded",
                "domain_pack/story.py::P.k: changed since abc with no clean mutation gate recorded",
                f"{SPELL}::g: in docs/mutation/gate.json, but no such function (renamed or deleted)"]
    assert rerun(problems, "abc") == "run: uv run python scripts/mutation.py f P.k --lines abc --record"
    assert rerun(problems[2:], "abc") is None     # an orphan is fixed in gate.json, not by a run


def test_a_plant_says_its_failure_line_and_a_flag_is_never_a_test(capsys):
    """Retro 1b-3b-2-3 (P58-108's paste): --plant printed pytest's last 3 lines, never the `E` line
    a plant's proof pastes; `--tests=-rf`, tried to get it, ran the whole suite as a 'plant'."""
    if not _IN_GIT:   # a real plant is a `git worktree add`: the Linux image's copy has no .git
        pytest.skip("a plant runs in a worktree of HEAD; this copy isn't a checkout")
    import subprocess
    import sys
    from scripts.mutation import failure_line
    out = ("F\n___ test_x ___\n    def test_x():\n>       assert f() == 2\nE       assert 1 == 2\n"
           "E        +  where 1 = f()\n1 failed in 0.1s\n")
    assert failure_line(out) == "E       assert 1 == 2"
    assert failure_line("1 passed in 0.1s\n") is None
    # a real plant prints it (P14 of 1b-3b-2-3: its line was pasted from the red commit by hand)
    assert plant("scripts/ledger.py", 'head == branch or head == "HEAD" and branch in _git(',
                 'head == branch or False and branch in _git(',
                 ["tests/test_wall_clock.py::test_an_unmerged_branch_is_found_from_a_detached_checkout_of_its_tip"],
                 None) == 0
    assert "E       assert (None)" in capsys.readouterr().out
    p = subprocess.run([sys.executable, str(ROOT / "scripts/mutation.py"), "f", "--tests=-rf"],
                       capture_output=True, text=True, timeout=60)   # the tests: ["-rf"]
    assert p.returncode == 2 and "-rf" in p.stderr and "not a test" in p.stderr


def test_plants_runs_every_row_says_each_and_a_bad_row_never_stops_the_run(tmp_path, capsys):
    """1b-3b-2-4 env R3: each Part rewrote a scratch runner for its plants (12 proofs), and this
    Part's printed an empty line for 8 plants that never ran. `--plants FILE` reads a committed
    list (a literal: nothing runs), says CAUGHT, MISSED or ERROR with its reason on every row, keeps
    the source-guard tests (the hook's own), and a bad row is an ERROR row, never the end."""
    if not _IN_GIT:
        pytest.skip("a plant runs in a worktree of HEAD; this copy isn't a checkout")
    from scripts.mutation import plants
    old = 'head == branch or head == "HEAD" and branch in _git('
    wall = ["tests/test_wall_clock.py::test_an_unmerged_branch_is_found_from_a_detached_checkout_of_its_tip"]
    hook = ["tests/test_shell_edit_hook.py::test_the_hook_refuses_a_write_into_a_repo_file_and_nothing_else"]
    f = tmp_path / "plants.py"
    f.write_text("# a Part's plants\nPLANTS = " + repr([
        {"name": "p1 the ledger's branch check", "file": "scripts/ledger.py", "old": old,
         "new": old.replace('head == "HEAD"', "False"), "tests": wall},
        {"name": "p2 an old text twice", "file": "scripts/ledger.py", "old": "def ",
         "new": "def  ", "tests": wall},
        {"name": "p3 a misspelt key", "file": "scripts/ledger.py", "old": old, "new": old,
         "test": wall},
        {"name": "p4 the hook allows", "file": "scripts/hooks/no_shell_edits.sh",
         "old": 'permissionDecision: "deny"', "new": 'permissionDecision: "allow"', "tests": hook},
    ]) + "\n")
    assert plants(str(f)) == 2
    lines = capsys.readouterr().out.splitlines()
    row = {ln.split("  ")[0]: ln for ln in lines if ln.startswith("p")}
    assert "CAUGHT" in row["p1 the ledger's branch check"]
    assert "E       assert (None)" in row["p1 the ledger's branch check"]
    assert "ERROR" in row["p2 an old text twice"] and "occurs" in row["p2 an old text twice"]
    assert "ERROR" in row["p3 a misspelt key"] and "test" in row["p3 a misspelt key"]
    # a source-guard test runs here; without jq (the Linux image) it skips: an ERROR, never MISSED
    assert ("CAUGHT" if shutil.which("jq") else "ERROR") in row["p4 the hook allows"]
    assert lines[-1] == f"{2 if shutil.which('jq') else 1} of 4 caught"


def test_plants_refuses_an_uncommitted_file_before_any_worktree(tmp_path, monkeypatch):
    import scripts.mutation as m
    monkeypatch.setattr(m, "uncommitted", lambda paths, root=m.ROOT: ["scripts/ledger.py"])
    monkeypatch.setattr(m, "worktree", lambda: (_ for _ in ()).throw(AssertionError("ran")))
    f = tmp_path / "plants.py"
    f.write_text('PLANTS = [{"name": "a", "file": "scripts/ledger.py", "old": "x", "new": "y",'
                 ' "tests": ["tests/test_wall_clock.py"]}]\n')
    with pytest.raises(SystemExit) as e:
        m.plants(str(f))
    assert e.value.code == 2


def test_plants_with_nothing_to_test_never_pass(tmp_path, monkeypatch, capsys):
    """Audit: an empty list printed "0 of 0 caught" and exited 0, and a row with `tests: []` ran
    the whole suite, so CAUGHT meant any test anywhere failed."""
    import scripts.mutation as m
    monkeypatch.setattr(m, "worktree", lambda: (_ for _ in ()).throw(AssertionError("ran")))
    f = tmp_path / "plants.py"
    f.write_text("PLANTS = []\n")
    assert m.plants(str(f)) == 2
    f.write_text('PLANTS = [{"name": "p", "file": "scripts/ledger.py", "old": "x", "new": "y",'
                 ' "tests": []}]\n')
    assert m.plants(str(f)) == 2
    assert "p  ERROR  " in capsys.readouterr().out


def test_the_stats_phase_is_estimated_from_its_last_run_on_this_host():
    """Retro 1b-3b-2-3: the stats phase printed nothing for 3.4 h and a guess (1-2 h) was told to
    the user, who asked twice what it would cost. Its time is measured per host and said first."""
    from scripts.mutation import stats_estimate
    runs = [{"host": "aws", "files": 100, "s": 7200.0}, {"host": "mac", "files": 2, "s": 60.0},
            {"host": "aws", "files": 115, "s": 12240.0}]
    assert stats_estimate(runs, "aws", 115) == "~3.4 h (115 test files took 3.4 h on this host last time)"
    assert stats_estimate(runs, "aws", 230) == "~6.8 h (115 test files took 3.4 h on this host last time)"
    assert stats_estimate(runs, "mac", 2) == "~1 min (2 test files took 1 min on this host last time)"
    assert stats_estimate(runs, "new", 5) == "no stats phase measured on this host yet"


def test_a_stats_phase_is_timed_only_when_it_ran_and_a_cut_line_is_skipped(tmp_path):
    """The branch's review: the timing write was untested (a reused-stats run logged as ~2 s
    makes the next estimate '~0 min'), and a line cut by a kill mid-append broke every later run."""
    import os
    from scripts.mutation import host_kind, note_stats_time, stats_estimate, stats_progress, stats_runs
    path = tmp_path / "durations.jsonl"
    note_stats_time(path, reused=True, wrote=True, files=3, s=2)
    note_stats_time(path, reused=False, wrote=False, files=3, s=60)
    assert stats_runs(path) == []
    note_stats_time(path, reused=False, wrote=True, files=3, s=60)
    with path.open("a") as f:
        f.write('{"host": "x", "fi')   # a kill mid-append
    assert stats_runs(path) == [{"host": host_kind(), "files": 3, "s": 60}]
    assert stats_estimate(stats_runs(path), host_kind(), 6) == "~2 min (3 test files took 1 min on this host last time)"
    # each run its own log: two runs from one checkout never read each other's output
    assert str(os.getpid()) in stats_progress().name


def test_a_record_naming_part_of_the_refused_functions_stops_in_main(monkeypatch, capsys):
    """The branch's test review: record_split was tested, its call in main() wasn't (R1 planted
    in the helper); a dropped call costs another ~3.4 h stats phase."""
    import scripts.mutation as m
    refused = ["a.py::f: changed since abc with no clean mutation gate recorded",
               "a.py::P.k: changed since abc with no clean mutation gate recorded"]
    monkeypatch.setattr(m, "check", lambda ref, root=m.ROOT: refused if ref == "abc" else [])
    monkeypatch.setattr(m, "record_tests", lambda names, given, root=m.ROOT, **k: ["tests/test_x.py"])
    monkeypatch.setattr(sys, "argv", ["mutation.py", "f", "--lines", "abc", "--record"])
    with pytest.raises(SystemExit) as e:
        m.main()
    err = capsys.readouterr().err
    assert e.value.code == 2 and "leaves out P.k" in err and "f P.k --lines abc --record" in err


def test_a_record_names_every_function_the_gate_refuses_never_a_part():
    """Retro 1b-3b-2-3: a 'narrow' record of 9 refused functions, then a 'full' one of the other 9,
    each selected other callers' tests, so the second paid mutmut's serial stats phase again
    (~3.4 h on AWS; the mutants took 2 min). One record of all of them pays it once."""
    problems = [f"{SPELL}::f: changed since abc with no clean mutation gate recorded",
                "domain_pack/story.py::P.k: changed since abc with no clean mutation gate recorded",
                f"{SPELL}::g: in docs/mutation/gate.json, but no such function (renamed or deleted)"]
    said = record_split(problems, ["f"])
    assert said and "P.k" in said and "f P.k --lines" in said   # the one run, as rerun prints it
    assert record_split(problems, ["P.k", "f"]) is None
    assert record_split(problems, ["f", "P.k", "h"]) is None    # more than refused: a re-record
    assert record_split(problems[2:], ["f"]) is None            # nothing refused


# caller_tests finds files with `git grep`: mutmut's copy is an untracked folder (5.8c: the gate's
# own baseline failed here, the search finding nothing in it); no git at all (the Linux image's
# copies) is no checkout either
_IN_GIT = bool(shutil.which("git")) and subprocess.run(
    ["git", "-C", str(ROOT), "ls-files", "--error-unmatch", "scripts/mutation.py"],
    capture_output=True).returncode == 0
needs_git = pytest.mark.skipif(not _IN_GIT, reason="the caller search reads git; this copy isn't")


@needs_git
def test_the_gates_rerun_command_runs_as_printed():
    """Retro Domain 8: the hint said '--tests <each function's callers' test files>' and the
    hand-picked list missed test_second_pack.py. The printed run picks them itself (no --tests):
    the tests that name the function, and those that import a module calling it."""
    problems = ["domain_pack/story.py::glossary_hits: changed since abc with no clean mutation gate recorded"]
    assert "--tests" not in rerun(problems, "abc")
    tests = record_tests(["glossary_hits"], None)
    assert {"tests/test_unit_words.py", "tests/test_second_pack.py",   # name it
            "tests/test_intake_agent.py"} <= set(tests)                # import agents.intake_agent
    assert all(t.startswith("tests/") and t.endswith(".py") for t in tests)


@needs_git
def test_a_record_runs_every_callers_tests_never_a_hand_picked_few():
    """Retro 5.8b hardening (PR9-02's third time): the hint printed the callers' tests, but main
    still required --tests, so each re-record ran a shorter hand-picked list and showed a
    different survivor (five runs where one would do). A record runs them all by default, and a
    list that leaves one out is refused, naming it."""
    callers = record_tests(["glossary_hits"], None)
    assert {"tests/test_unit_words.py", "tests/test_second_pack.py"} <= set(callers)
    assert callers == runnable(callers)   # the source guards are left out here too
    with pytest.raises(ValueError, match="test_second_pack.py"):
        record_tests(["glossary_hits"], ["tests/test_unit_words.py"])
    assert record_tests(["glossary_hits"], [*callers, "tests/test_x.py"])[-1] == "tests/test_x.py"


_CALLERS = {
    "pyproject.toml": '[tool.mutmut]\nsource_paths = ["pkg/"]\n',
    "pkg/__init__.py": "",
    "pkg/m.py": "def lookup():\n    return 1\n",
    "pkg/other.py": "def lookup():\n    return 2\n",
    "pkg/caller.py": "from pkg.m import lookup\n\ndef g():\n    return lookup()\n",
    "pkg/sub/__init__.py": "",
    "pkg/sub/rel.py": "from ..m import lookup\n\ndef h():\n    return lookup()\n",
    # must pick: each reaches pkg/m.py a different way
    "tests/test_direct.py": "from pkg.m import lookup\n",
    "tests/test_package_form.py": "from pkg import m\n\ndef test():\n    m.lookup()\n",
    "tests/test_deep.py": "from pkg.caller import g\n",
    "tests/test_relative.py": "from pkg.sub.rel import h\n",
    "tests/test_late.py": "def test():\n    from pkg.m import lookup\n",
    "tests/test_path.py": 'import subprocess\nsubprocess.run(["python", "pkg/m.py"])  # lookup\n',
    "tests/test_child.py": 'n = 1\ncode = f"""from pkg.m import lookup\nprint(lookup() + {n})"""\n',
    "tests/test_dash_c.py": 'cmd = ["python", "-c", "import pkg.m as m; print(m.lookup())"]\n',
    "tests/test_unread.py": "def (:\n    lookup\n",   # won't parse: may reach anything, so kept
    # must not pick: names it, imports only the other definition, or nothing of pkg
    "tests/test_other.py": "from pkg.other import lookup\n",
    "tests/test_unrelated.py": "def test():\n    lookup = 3\n    assert lookup\n",
}
_MUST_PICK = {"tests/test_direct.py", "tests/test_package_form.py", "tests/test_deep.py",
              "tests/test_relative.py", "tests/test_late.py", "tests/test_path.py",
              "tests/test_child.py", "tests/test_dash_c.py", "tests/test_unread.py"}


@pytest.mark.skipif(not shutil.which("git"), reason="the caller search reads git")
def test_a_record_picks_every_test_that_imports_the_function_never_one_that_only_names_it(tmp_path):
    """Part 2-tools (1b-3c's largest time sink): a bare name picked every test file that spelled
    it, so `check` (scripts/evidence.py's) pulled 111 test files into its record, ~70 min of
    stats each of three times. A test is kept only when its imports reach the file defining the
    function: each way of reaching it is a row here (a plant dropping one turns this red)."""
    from scripts.mutation import caller_tests
    for path, text in _CALLERS.items():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(text)
    for cmd in (["init", "-q"], ["config", "user.name", "t"], ["config", "user.email", "t@t"],
                ["add", "-A"]):
        subprocess.run(["git", "-C", str(tmp_path), *cmd], check=True, capture_output=True)
    picked = set(caller_tests(["lookup"], tmp_path, {"lookup": {"pkg/m.py"}}))
    assert picked == _MUST_PICK
    # with no diff to say which: every file defining the name, still never a name-only test
    assert set(caller_tests(["lookup"], tmp_path)) == _MUST_PICK | {"tests/test_other.py"}


def test_a_record_narrows_to_the_files_its_diff_changes_the_function_in(monkeypatch, tmp_path):
    """Review (2-tools): the record's narrowing (`defining`, from the ref's changed lines) had no
    test: a bare `check` or a `Class.meth` named by its method missed made the pick wrong."""
    import scripts.mutation as m
    (tmp_path / "a.py").write_text("def check():\n    return 1\n\nclass P:\n    def kpi(self):\n"
                                   "        return 2\n")
    (tmp_path / "b.py").write_text("def check():\n    return 3\n")
    monkeypatch.setattr(m, "ROOT", tmp_path)
    monkeypatch.setattr(m, "changed_lines", lambda ref: {"a.py": {2, 6}} if ref == "abc" else {})
    assert m.defining(["check", "kpi", "P.kpi", "gone"], "abc") == {
        "check": {"a.py"}, "kpi": {"a.py"}, "P.kpi": {"a.py"}}   # b.py's check is unchanged


def test_a_records_main_narrows_by_its_lines_ref(monkeypatch):
    import scripts.mutation as m
    seen = {}

    def record_tests(names, given, root=m.ROOT, ref=None):
        seen["ref"] = ref
        raise ValueError("stop here")
    monkeypatch.setattr(m, "record_tests", record_tests)
    monkeypatch.setattr(sys, "argv", ["mutation.py", "f", "--lines", "abc", "--record"])
    with pytest.raises(SystemExit):
        m.main()
    assert seen == {"ref": "abc"}


def test_the_hooks_nightly_warning_names_the_failed_jobs_and_is_said_last():
    """Retro 5.8b hardening (P58-21 recurred): a run-level warning, said before ruff and the
    suites, was cut by `git push | tail` and named no job, so a red security job went unread."""
    hook = (ROOT / ".githooks/pre-push").read_text()
    assert '.conclusion == "failure") | .name' in hook   # the failed jobs, by name
    assert hook.rindex("WARNING: the last nightly") > hook.index('echo "pre-push: all checks passed"')


def test_the_hooks_nightly_warning_names_the_failed_tests():
    """5.8c Part 5 (P58-21 recurred): "backend (2)" read as the flake fixed on the branch, and a new
    property-D failure in that job sat two nights unread. One parser (scripts/nightly.py) for the
    hook and Step 0, on a log in gh's shape, with a Hypothesis frame said twice."""
    from scripts.nightly import failures
    p ="backend (2)\tUNKNOWN STEP\t2026-11-29T17:45:28.3Z "
    frame = [p + "E                   Draw 1:   customer_id    created",
             p + "E                   0          c0 2025-04-23",
             p + "E                   1          c1 2023-06-24"]
    log = "\n".join([*frame, p + "E                   Explanation:",
                     p + "FAILED tests/test_properties.py::test_d_x[subscription_list] - E: churned_mrr",
                     p + "FAILED tests/test_a.py::test_b - E", p + "FAILED tests/test_a.py::test_b - E",
                     *frame])
    tests, draws = failures(log)
    assert tests == ["tests/test_a.py::test_b", "tests/test_properties.py::test_d_x[subscription_list]"]
    assert draws == ["Draw 1:   customer_id    created\n0          c0 2025-04-23\n"
                     "1          c1 2023-06-24"]
    hook = (ROOT / ".githooks/pre-push").read_text()
    assert 'scripts/nightly.py --tests "${night%% *}"' in hook
    assert "Tests: ${night_tests" in hook.split("WARNING: the last nightly", 1)[1]


def test_the_hook_and_ci_both_run_the_gate():
    """The hook is opt-in (core.hooksPath) and skippable (--no-verify), so CI runs the same
    check; CI's checkout needs the history for the merge-base."""
    hook = (ROOT / ".githooks/pre-push").read_text()
    ci = (ROOT / ".github/workflows/ci.yml").read_text()
    call = 'scripts/mutation.py --check "$(git merge-base HEAD origin/main)"'
    # the hook reads the base once, as its own assignment (PR #40 review: a failed merge-base
    # inside an argument scanned nothing)
    assert 'base=$(git merge-base HEAD origin/main)' in hook
    assert 'scripts/mutation.py --check "$base"' in hook
    job = ci.split("\n  zero-suites:", 1)[1].split("\n  frontend:", 1)[0]
    assert call in job and "fetch-depth: 0" in job


def test_the_post_commit_hook_shows_the_gates_problems():
    """1b-3c retro (P58-129): the gate warns after every commit. Git ignores a post-commit hook's
    status, so a silenced hook would go unseen: the problems are on stderr, kept; stdout dropped."""
    hook = (ROOT / ".githooks/post-commit").read_text()
    assert 'scripts/mutation.py --check "$base" 2>&1 >/dev/null |' in hook
    assert "sed 's/^pre-push: /" in hook
    assert 'print(f"pre-push: {p}", file=sys.stderr)' in (ROOT / "scripts/mutation.py").read_text()


def test_a_changed_product_file_outside_source_paths_is_named_never_silently_skipped():
    """Retro 5.7b-3: guardrails.py sat in also_copy only, so --changed-since never mutated its
    changed lines and said nothing; the gate found it at the end, a run late."""
    paths = ["domain_pack/", "agents/claims.py"]
    changed = ["domain_pack/kpi.py", "agents/claims.py", "guardrails.py", "agents/x.py",
               "tests/test_x.py", "scripts/y.py", "evals/reference_kpis.py", "docs/a.md",
               "frontend/e2e/s.ts"]
    assert outside_source_paths(changed, paths) == ["agents/x.py", "guardrails.py"]


def test_the_gate_that_guards_tests_is_itself_gated():
    """Retro 1b-v-1: scripts/evidence.py had no mutation gate; a review's 16 hand mutations, 9
    survived the suite called green. Its tests that build their own repos stay out of
    SOURCE_GUARDS, so mutmut's copy (no git repo) can still reach it."""
    from scripts.mutation import SOURCE_GUARDS
    assert {"scripts/evidence.py", "scripts/ledger.py"} <= set(GATED)
    assert "tests/test_evidence.py" not in SOURCE_GUARDS


def test_every_gated_file_is_one_mutmut_mutates():
    import tomllib
    paths = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["mutmut"]["source_paths"]
    assert outside_source_paths(list(GATED), paths) == []


def test_a_named_function_no_source_path_defines_is_refused_before_any_worktree(tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "a.py").write_text("def f():\n    return 1\n\nclass P:\n    def k(self):\n"
                                           "        return 2\n")
    (tmp_path / "g.py").write_text("def h():\n    return 3\n")
    assert undefined(["f", "P.k", "h"], ["pkg/"], tmp_path) == ["h"]
    assert undefined(["f", "h"], ["pkg/", "g.py"], tmp_path) == []


def test_the_committed_gate_is_well_formed():
    """Every key names a file that exists; every equivalent says why."""
    gate = json.loads((ROOT / "docs/mutation/gate.json").read_text())
    for key, entry in gate.items():
        assert "::" in key and Path(ROOT / key.split("::")[0]).is_file(), key
        assert all(e.keys() == {"old", "new", "n", "reason"} and e["reason"].strip()
                   for e in entry["equivalents"]), key


def test_a_red_selected_test_stops_the_run_before_its_hour_of_stats(tmp_path):
    """5.8c Part 6a: mutmut's stats phase runs the selected tests serially (~1 h) and dies on the
    first red one: twice, on a commit subject the retro history test read. The run now runs them
    once in parallel first and stops on red, naming it."""
    from scripts.mutation import preflight
    (tmp_path / "test_ok.py").write_text("def test_ok():\n    assert True\n")
    (tmp_path / "test_red.py").write_text("def test_red():\n    assert False\n")
    assert preflight(["test_ok.py"], tmp_path) is None
    red = preflight(["test_ok.py", "test_red.py"], tmp_path)
    assert red is not None and "test_red.py::test_red" in red


def test_a_test_too_slow_for_the_hang_bound_is_refused_by_the_preflight(tmp_path, monkeypatch):
    """1b-v-m m2 on AWS: the slowest call (294 s) was refused by the hang bound's cap after the
    3 h stats run. The preflight times the tests and refuses it before the stats."""
    import scripts.mutation as m
    (tmp_path / "test_slow.py").write_text("import time\ndef test_slow():\n    time.sleep(1.5)\n")
    assert m.preflight(["test_slow.py"], tmp_path) is None   # 1.5 s: well under the cap
    monkeypatch.setattr(m, "BOUND_CAP_S", 2)
    with pytest.raises(SystemExit, match="slowest"):
        m.preflight(["test_slow.py"], tmp_path)


@needs_git   # it reads this checkout's HEAD tree; the Linux image gets copies (P58-109)
def test_the_stats_hour_is_kept_and_reused_for_the_same_tree_tests_and_host(monkeypatch):
    """1b-v-m m2 on AWS: each failure after the stats run (hang bound, OOM-killed mutants) cost
    the whole 3 h again: the worktree took mutmut-stats.json with it. A run keeps the stats under
    a key of the tests, HEAD's tree and the host (its timings set the hang bound) and the next
    run loads them; mutmut then measures only new tests."""
    import scripts.mutation as m
    a = m.cached_stats(["tests/a.py"])
    assert a == m.cached_stats(["tests/a.py"]) and a.parent == m.STATS_CACHE
    assert a != m.cached_stats(["tests/a.py", "-k", "x"])   # -k stays part of the selection
    monkeypatch.setattr(m.socket, "gethostname", lambda: "another-host")
    assert a != m.cached_stats(["tests/a.py"])
    src = (ROOT / "scripts/mutation.py").read_text()
    body = src[src.index("def main("):]
    # placed after the preflight (its tree is mutants/ renamed) and before mutmut's stats run;
    # kept as soon as mutmut wrote it, before any refusal
    assert (body.index("preflight(tests, tree, wt)") < body.index("shutil.copy(cached, stats)")
            < body.index('"no_such_mutant"') < body.index("shutil.copy(stats, cached)")
            < body.index("unreached(measured"))


def test_the_preflight_runs_in_the_tree_mutmuts_stats_run_in(tmp_path):
    """5.8c 1b-v-m m2 (P58-67's class, after P58-81, Dockerfile and README): the preflight ran in the
    git worktree, mutmut's stats in `mutants/` (source_paths + also_copy + its defaults only), so a
    test reading `.gitignore` passed the preflight and killed the record 52 min into its stats.
    Like Stryker's dry run in its sandbox, the preflight now runs in mutmut's own copy, built by
    mutmut's own copy functions: no second list of files to drift."""
    from scripts.mutation import mutmut_tree, preflight
    (tmp_path / "src.py").write_text("X = 1\n")
    (tmp_path / "data.txt").write_text("read by a test\n")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_reads.py").write_text(
        "from pathlib import Path\n"
        "def test_reads():\n"
        "    assert (Path(__file__).resolve().parents[1] / 'data.txt').exists()\n")
    cfg = '[tool.mutmut]\nsource_paths = ["src.py"]\nalso_copy = [{}]\n'
    (tmp_path / "pyproject.toml").write_text(cfg.format(""))
    assert preflight(["tests/test_reads.py"], tmp_path) is None   # the worktree: green, the miss
    with mutmut_tree(tmp_path) as tree:
        assert tree != tmp_path and (tree / "src.py").exists() and (tree / "tests").is_dir()
        red = preflight(["tests/test_reads.py"], tree)
    assert red is not None and "test_reads.py::test_reads" in red
    assert not (tmp_path / "mutants").exists() and not tree.exists()   # mutmut builds its own
    (tmp_path / "pyproject.toml").write_text(cfg.format('"data.txt"'))
    with mutmut_tree(tmp_path) as tree:
        assert preflight(["tests/test_reads.py"], tree) is None
    src = (ROOT / "scripts/mutation.py").read_text()
    # it runs in the tree; wt only places its temp files beside the worktree (P58-67 rec 4)
    assert "preflight(tests, wt" not in src and "preflight(tests, tree, wt)" in src
    from scripts.mutation import SOURCE_GUARDS, runnable   # what this preflight found, left out
    assert {"tests/test_push_checks.py", "tests/test_shell_edit_hook.py",
            "tests/test_parser_bounds.py"} <= SOURCE_GUARDS
    assert runnable(["tests/test_push_checks.py", "tests/test_evidence.py"]) == ["tests/test_evidence.py"]


GIT_ON_REPO = r"""["'](?:ls-files|grep|clone)["']"""


def test_every_test_that_lists_greps_or_clones_the_repo_is_a_source_guard():
    """1b-3b-2-3: test_imports_resolve (PR #52) asked `git ls-files` for the repo's files; mutmut's
    copy is no git repo, so it listed none and a record's preflight was red at its first run. Part
    2-tools: `git grep` and `git clone` fail there the same way (measured: guards.txt). A test file
    whose text runs one is a source guard by its text."""
    import re
    from scripts.mutation import SOURCE_GUARDS
    runs = {f"tests/{p.name}" for p in (ROOT / "tests").glob("test_*.py")
            if re.search(GIT_ON_REPO, p.read_text())}
    assert {"tests/test_imports_resolve.py", "tests/test_evals.py",   # no vacuous pass: each verb
            "tests/test_evidence_history.py"} <= runs
    assert runs - SOURCE_GUARDS == set()
    # and no stale entry: each guard file exists (a renamed test left its old name here)
    assert {g for g in SOURCE_GUARDS if not (ROOT / g).is_file()} == set()


@pytest.mark.skipif(not shutil.which("git"), reason="the copy is what git tracks")
def test_mutmuts_copy_is_every_tracked_file(tmp_path):
    """Part 2-tools (P58-67's class, five times: P58-81, the Dockerfile, the README, `.gitignore`,
    then test_read_gate's `.dockerignore`s and frontend/Dockerfile): `also_copy` was a hand list,
    and each time a test read a tracked file it lacked, a record's preflight or stats phase died.
    The copy is now every top-level entry git tracks (a fresh worktree holds nothing else), but a
    whole source_paths entry, which mutmut copies and mutates itself. An untracked file is never
    copied at the top; one inside a tracked folder would be, which a fresh worktree never holds."""
    import tomllib

    from scripts.mutation import copied, mutmut_tree, preflight, worktree_config
    files = {"src.py": "X = 1\n", "docs/notes/x.md": "read by a test\n", "pkg/m.py": "Y = 2\n",
             "pyproject.toml": '[tool.mutmut]\nsource_paths = ["src.py", "pkg/"]\n'
                               "[tool.pytest.ini_options]\n",
             "tests/test_reads.py": "from pathlib import Path\ndef test_reads():\n    assert (Path("
                                    "__file__).resolve().parents[1] / 'docs/notes/x.md').exists()\n"}
    for path, text in files.items():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(text)
    for cmd in (["init", "-q"], ["config", "user.name", "t"], ["config", "user.email", "t@t"],
                ["add", "-A"]):
        subprocess.run(["git", "-C", str(tmp_path), *cmd], check=True, capture_output=True)
    (tmp_path / "scratch.txt").write_text("untracked\n")
    copy = copied(tmp_path)
    assert copy == ["docs/", "pyproject.toml", "tests/"]   # src.py and pkg/ are source paths
    cfg = tmp_path / "pyproject.toml"
    cfg.write_text(worktree_config(cfg.read_text(), ["tests/test_reads.py"], copy=copy))
    with mutmut_tree(tmp_path) as tree:
        assert (tree / "docs/notes/x.md").is_file() and not (tree / "scratch.txt").exists()
        assert preflight(["tests/test_reads.py"], tree) is None
    # the repo keeps no hand list: the derived one is the only copy
    assert "also_copy" not in tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["mutmut"]


def test_a_mutant_that_loops_forever_fails_its_test_never_a_timeout_and_never_a_fake_kill():
    """Retro 5.8c Part 6b (Part 2's class again): a mutant made a refund loop ask a fake forever;
    mutmut counted a timeout, a timeout can't be named, and a 2 h record was lost. The mutant run
    bounds each test at 10× the slowest test mutmut itself measured (its stats: serial, over the
    mutated copies, the cold first import included), at least 5 s, through pytest-timeout's
    environment variable: never mutmut's config, which would re-run the stats hour and bound the
    stats run too (the first bound, from the parallel preflight, failed its first cold test)."""
    from scripts.mutation import ENV, hang_bound, mutant_env
    stats = {"duration_by_test": {"tests/a.py::test_x": 21.3, "tests/b.py::test_y": 0.2}}
    assert hang_bound(stats) == 213        # the slowest call, measured where mutants run
    assert hang_bound({"duration_by_test": {"t.py::test_z": 0.01}}) == 5
    assert hang_bound({}) == 5
    # PR #40 review: never above mutmut's own smallest limit ((0 + COLD_START_S) × 15 wall), or
    # mutmut calls the hang a timeout first; a test too slow for that bound is refused
    # round 3: the cap leaves the cold start AND the hung test's setup, teardown and pytest's
    # start inside mutmut's limit: (0 + 60) × 15 − 2 × 60 (round 2's − 30 left ~10 s)
    # m2 on AWS: its slowest call is 294 s (74 s on the Mac); 30 s capped it at 390
    assert hang_bound({"duration_by_test": {"t.py::slow": 100.0}}) == 780
    assert hang_bound({"duration_by_test": {"t.py::slow": 294.0}}) == 780   # AWS's slowest
    assert hang_bound({"duration_by_test": {"t.py::slow": 390.0}}) == 780   # 2× just fits
    with pytest.raises(SystemExit, match="slowest"):
        hang_bound({"duration_by_test": {"t.py::slower": 391.0}})
    env = mutant_env(stats, Path("/tmp/x/hang.log"))
    assert env["PYTEST_TIMEOUT"] == "213" and "PYTEST_TIMEOUT" not in ENV
    assert env["ANALYSTAI_HANG_LOG"] == "/tmp/x/hang.log"
    assert {k: v for k, v in env.items() if k not in ("PYTEST_TIMEOUT", "ANALYSTAI_HANG_LOG",
                                                      "ANALYSTAI_MUTANT_MEMORY")} == ENV
    src = (ROOT / "scripts/mutation.py").read_text()
    assert "pytest_add_cli_args = " not in src    # the config would bound stats too
    import pytest_timeout  # noqa: F401


def test_the_mutant_run_gets_the_bound_and_names_each_mutant_it_killed(tmp_path, monkeypatch):
    """PR #40 review: nothing checked that main() hands the bound to `mutmut run` (reverting that
    one line left every test green), and a mutant killed only by the bound (a slow equivalent)
    read as an ordinary kill. The run is one function; it reads the bound's kills back by name."""
    import scripts.mutation as m
    seen = {}

    def run(cmd, **kw):
        seen.update(cmd=cmd, env=kw["env"])
        (tmp_path / m.HANG_LOG).write_text("connectors.x.x_f__mutmut_3\n")
        return subprocess.CompletedProcess(cmd, 0, "", "")
    monkeypatch.setattr(m.subprocess, "run", run)
    stats = {"duration_by_test": {"t.py::a": 1.0}}
    _, bound_killed = m.run_mutants(tmp_path, ["*.x_f__mutmut_*"], stats, log=True)
    assert seen["cmd"][-2:] == ["run", "*.x_f__mutmut_*"]
    assert seen["env"]["PYTEST_TIMEOUT"] == "10"
    assert seen["env"]["ANALYSTAI_HANG_LOG"] == str(tmp_path / m.HANG_LOG)
    assert bound_killed == ["connectors.x.x_f__mutmut_3"]

    # the conftest hook, for real: the bound's failure under a mutant names it; a plain failure
    # and a run outside a mutant name nothing
    monkeypatch.undo()   # the real subprocess.run from here
    # CI's shard and shuffle set on purpose (PR #41's CI: the inner run inherited CI_SHARD=1/4,
    # was sharded too and lost the slow test): the inner run reads every selected test
    monkeypatch.setenv("CI_SHARD", "1/4")
    monkeypatch.setenv("TEST_ORDER_SEED", "7")
    from scripts.mutation import SELECTION_ENV
    (tmp_path / "test_slow.py").write_text(
        "import time\ndef test_slow():\n    time.sleep(3)\ndef test_red():\n    assert False\n")
    def bounded(mutant):
        hang = tmp_path / f"{mutant or 'none'}.log"
        subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "tests.conftest",
                        "-p", "no:cacheprovider", "--timeout", "1", "-o", "timeout_func_only=true",
                        "--rootdir", str(tmp_path), str(tmp_path / "test_slow.py")],
                       cwd=ROOT, capture_output=True, text=True,
                       env={**{k: v for k, v in os.environ.items() if k not in SELECTION_ENV},
                            "ANALYSTAI_HANG_LOG": str(hang),
                            "MUTANT_UNDER_TEST": mutant, "ENCRYPTION_KEY": "x"})
        return hang.read_text().split() if hang.is_file() else []
    assert bounded("connectors.x.x_f__mutmut_7") == ["connectors.x.x_f__mutmut_7"]
    assert bounded("") == []


@pytest.mark.skipif(sys.platform != "linux", reason="RLIMIT_DATA is enforced on Linux only")
def test_a_mutant_that_allocates_forever_fails_its_test_and_is_named(tmp_path):
    """1b-v-m m2 on AWS: two `changes` mutants grew a list forever (12 and 22 GB); the kernel
    OOM-killed them (exit -9) before the 780 s hang bound, and the record refused the run. Under a
    mutant the conftest bounds the test process's new memory: the test fails with MemoryError, a
    kill, named beside the hang bound's for a human to read."""
    from scripts.mutation import MUTANT_MEMORY, SELECTION_ENV, mutant_env
    assert mutant_env({}, tmp_path / "h.log")["ANALYSTAI_MUTANT_MEMORY"] == str(MUTANT_MEMORY)
    (tmp_path / "test_grows.py").write_text(
        # 3 GB at most, never forever: unbounded, it passes rather than eat the host's memory
        "def test_grows():\n    x = []\n    for _ in range(300):\n        x.append(bytearray(10**7))\n")
    hang = tmp_path / "hang.log"
    run = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "tests.conftest",
                          "-p", "no:cacheprovider", "--rootdir", str(tmp_path),
                          str(tmp_path / "test_grows.py")], cwd=ROOT, capture_output=True,
                         text=True, timeout=120,
                         env={**{k: v for k, v in os.environ.items() if k not in SELECTION_ENV},
                              "ANALYSTAI_HANG_LOG": str(hang),
                              # room for OpenBLAS's threads, started after the bound (300 MB wasn't)
                              "ANALYSTAI_MUTANT_MEMORY": str(2**30),
                              "MUTANT_UNDER_TEST": "connectors.x.x_f__mutmut_9",
                              "ENCRYPTION_KEY": "x"})
    assert run.returncode == 1 and "MemoryError" in run.stdout, run.stdout[-2000:]
    assert hang.read_text().split() == ["connectors.x.x_f__mutmut_9"]


def test_a_mutation_run_reads_every_selected_test_never_a_shard(monkeypatch):
    """PR #41's CI: a pytest started from code inherits the shard (CI_SHARD) or shuffle
    (TEST_ORDER_SEED) of the run that started it; a mutation run under them would read a subset
    of its tests and miss survivors. main() takes them out of the environment first."""
    from scripts.mutation import SELECTION_ENV, whole_selection
    monkeypatch.setenv("CI_SHARD", "1/4")
    monkeypatch.delenv("TEST_ORDER_SEED", raising=False)
    assert whole_selection() == ["CI_SHARD"]
    assert not any(v in os.environ for v in SELECTION_ENV)
    assert whole_selection() == []


def test_the_bound_times_the_call_mutmut_measured_and_mutmuts_limit_covers_a_cold_start():
    """Retro 5.8c Part 6b, the bound's second failure: mutmut's stats time a test's call only,
    and every mutant runs in a fresh fork, so its first test pays a cold import in fixture setup
    (~20 s, the run_env fixture); a setup-timed bound failed the clean run at 5 s. pytest-timeout
    times the call only (the phase mutmut measured), and mutmut's own limit gets the cold start
    as its constant, or it calls a hang a timeout before the bound fires."""
    from scripts.mutation import worktree_config
    text = ('[tool.pytest.ini_options]\nasyncio_mode = "auto"\n\n'
            '[tool.mutmut]\nsource_paths = ["x/"]\n')
    got = worktree_config(text, ["tests/test_a.py", "-k", "b"])
    assert got == ('[tool.pytest.ini_options]\ntimeout_func_only = true\nasyncio_mode = "auto"\n\n'
                   '[tool.mutmut]\npytest_add_cli_args_test_selection = '
                   '["tests/test_a.py", "-k", "b"]\ntimeout_constant = 60\n'
                   'timeout_multiplier = 15\nsource_paths = ["x/"]\n')   # ours, never a default
    with pytest.raises(SystemExit):
        worktree_config("[tool.mutmut]\n", [])   # no pytest table: the bound would time setup


def test_a_run_short_of_disk_stops_before_it_starts(monkeypatch):
    """5.8c retro: a record died at 'No space left on device' after its hour. Measured: a
    --lines run on two functions took 17.5 GB (22.2 → 4.7 GB free), so it refuses under 20 GB."""
    import shutil
    from scripts import mutation
    monkeypatch.setattr(shutil, "disk_usage", lambda _: shutil._ntuple_diskusage(0, 0, 19 * 2**30))
    assert "19.0 GB free" in mutation.short_of_disk()
    monkeypatch.setattr(shutil, "disk_usage", lambda _: shutil._ntuple_diskusage(0, 0, 21 * 2**30))
    assert mutation.short_of_disk() is None


class _Reached(Exception):
    pass


@pytest.mark.parametrize("lines, reaches", [(["--lines", "abc"], True), ([], False)])
def test_a_lines_run_reaches_its_stats_below_the_mutant_floor(monkeypatch, capsys, lines, reaches):
    """2-tools retro (1b-3d-1): the 20 GB floor refused a --lines run at 10.1 GB that placed no
    mutants (its stats phase writes one copy). A --lines run starts under the stats floor and is
    asked the mutant floor once it places any; a run of every mutant is asked it first."""
    import shutil
    from scripts import mutation as m
    monkeypatch.setattr(shutil, "disk_usage", lambda _: shutil._ntuple_diskusage(0, 0, 10 * 2**30))
    assert m.short_of_disk(placing=False) is None and "10.0 GB free" in m.short_of_disk()
    assert m.short_once_placed({}) is None   # placed none: 2-tools' refusal at 10.1 GB, gone
    assert "needs 20 GB" in m.short_once_placed({"ledger.x_f__mutmut_1": ("f", 3)})
    monkeypatch.setattr(shutil, "disk_usage", lambda _: shutil._ntuple_diskusage(0, 0, 5 * 2**30))
    assert "needs 6 GB" in m.short_of_disk(placing=False)   # the stats floor is a floor
    monkeypatch.setattr(shutil, "disk_usage", lambda _: shutil._ntuple_diskusage(0, 0, 10 * 2**30))
    monkeypatch.setattr(m, "_refuse_uncommitted", lambda paths: None)
    monkeypatch.setattr(m, "worktree", lambda: (_ for _ in ()).throw(_Reached()))
    monkeypatch.setattr(sys, "argv", ["mutation.py", "follows_problems", "--tests",
                                      "tests/test_nightly.py", *lines])
    if reaches:
        with pytest.raises(_Reached):
            m.main()
    else:
        assert m.main() == 2 and "placing mutants needs 20 GB" in capsys.readouterr().err


def _docker_says(monkeypatch, oom_names: str, pytest_rc: int = 1):
    """docker events answers `oom_names`; pytest (the preflight) exits `pytest_rc`."""
    from scripts import mutation

    def run(argv, **_):
        if argv[0] == "docker":
            assert "event=oom" in argv
            return subprocess.CompletedProcess(argv, 0, oom_names, "")
        return subprocess.CompletedProcess(argv, pytest_rc, "FAILED tests/x.py::t\n", "")
    monkeypatch.setattr(mutation.subprocess, "run", run)
    return mutation


def test_a_test_database_the_kernel_killed_during_a_run_is_named(monkeypatch):
    """P58-83: a reviewer's memory probes beside a record OOM-killed SQL Server in colima's VM; the
    preflight said only that two parity tests failed. A red run now names the killed database."""
    m = _docker_says(monkeypatch, "aai-mssql\nsome-other\naai-mssql\n")
    assert m.killed_beside(0) == ("aai-mssql OOM-killed during this run: something ran beside it "
                                  "in colima's VM (P58-83)")
    assert _docker_says(monkeypatch, "some-other\n").killed_beside(0) == ""   # ours only
    red = _docker_says(monkeypatch, "aai-mssql\n").preflight(["tests/x.py"], ROOT)
    assert "FAILED tests/x.py::t" in red and "aai-mssql OOM-killed" in red
    assert _docker_says(monkeypatch, "aai-mssql\n", pytest_rc=0).preflight(["t"], ROOT) is None


def test_no_docker_names_nothing(monkeypatch):
    from scripts import mutation

    def run(argv, **_):
        raise FileNotFoundError(argv[0])
    monkeypatch.setattr(mutation.subprocess, "run", run)
    assert mutation.killed_beside(0) == ""


@pytest.mark.parametrize("caller_key,child_key", [(None, "x"), ("caller-key", "caller-key"),
                                                  ("", "x")])   # review: an empty key refused too
def test_every_child_has_a_key_and_the_callers_wins(monkeypatch, caller_key, child_key):
    """Prose audit M2 (1b-3a): a run's children start in a worktree with no .env, so without the
    caller's ENCRYPTION_KEY each pytest that starts the API refused to start. The key is set for
    them ("x", as CI and the AWS host); a caller's own key is never overwritten."""
    from scripts import mutation
    if caller_key is None:
        monkeypatch.delenv("ENCRYPTION_KEY", raising=False)
    else:
        monkeypatch.setenv("ENCRYPTION_KEY", caller_key)
    env = mutation.child_env()
    assert env["ENCRYPTION_KEY"] == child_key
    assert env["HYPOTHESIS_PROFILE"] == "mutation" and env["PATH"] == os.environ["PATH"]
    assert mutation.child_env({"PYTEST_TIMEOUT": "9"})["PYTEST_TIMEOUT"] == "9"
    # the preflight and the stats run stay unbounded under pyproject's per-test bound (1b-3b-1
    # guards' review: AWS's slowest instrumented call is 294 s); not inherited: the plant run's
    # own environment had it
    monkeypatch.delenv("PYTEST_TIMEOUT", raising=False)
    assert mutation.child_env()["PYTEST_TIMEOUT"] == "0"
    # 1b-3b-2-3 retro, CI: a plant called from a sharded test inherited CI_SHARD, and its child
    # pytest deselected the one test it ran (exit 5); main() pops them, a caller of plant() didn't
    for name in mutation.SELECTION_ENV:
        monkeypatch.setenv(name, "2")
    assert not set(mutation.SELECTION_ENV) & set(mutation.child_env())


@pytest.mark.parametrize("argv,minutes", [(["f", "--lines", "origin/main", "--record"], 600),
                                          (["f", "--tests", "tests/test_a.py"], 120),
                                          (["--check", "origin/main"], 120)])
def test_a_record_sets_its_own_budget(argv, minutes):
    """Prose audit M2: live()'s 120 min cut a record (hours on AWS) unless LIVE_MAX_MINUTES was
    remembered; a --record now asks for 600 itself (LIVE_MAX_MINUTES still overrides, in live())."""
    from scripts import mutation
    assert mutation.budget_minutes(argv) == minutes


def test_the_flags_are_spelled_whole(monkeypatch, capsys):
    """1b-3a review: argparse took `--rec` for `--record`, so a record ran on the narrow budget
    (budget_minutes reads argv before parsing) and was cut. Prefixes are refused."""
    from scripts import mutation
    monkeypatch.setattr(sys, "argv", ["mutation.py", "f", "--lines", "origin/main", "--rec"])
    with pytest.raises(SystemExit) as e:
        mutation.main()
    # argparse's own refusal: a prefix read as --record fails later, with "--record" in its words
    assert e.value.code == 2 and "unrecognized arguments: --rec" in capsys.readouterr().err


@pytest.mark.parametrize("argv,refused", [
    (["f", "--tests", "tests/test_oracle.py"], True),
    (["f", "--tests", "tests/test_a.py", "tests/test_properties.py::test_p2"], True),
    (["f", "--tests", "tests/test_oracle.py", "-k", "fast"], True),
    (["f", "--tests", "./tests/test_oracle.py"], True),   # review: other spellings, the same file
    (["f", "--tests", str(ROOT / "tests" / "test_properties.py")], True),
    (["f", "--tests", "tests/"], True),                    # a directory that holds them
    (["f", "--tests", "tests/test_a.py"], False),
    (["--plant", "connectors/base.py", "a", "b", "--tests", "tests/test_properties.py"], False),
    (["f", "--lines", "origin/main", "--record"], False),   # the callers' tests may hold the oracle
])
def test_a_narrow_run_refuses_the_oracle_and_the_properties(monkeypatch, capsys, argv, refused):
    """Prose audit M6 (1b-3a): the oracle is ~6 of the 8.5 min the narrow files take, and a 4 h
    narrow run with it never finished (its results are lost when it's cut). A narrow --tests run
    refuses both files, whatever -k; a --record (the callers' own tests) and a --plant keep them."""
    from scripts import mutation

    class _PastTheRefusal(Exception):
        pass

    def past(*a, **k):
        raise _PastTheRefusal
    monkeypatch.setattr(mutation, "_refuse_uncommitted", past)
    monkeypatch.setattr(mutation, "record_tests", lambda names, tests, **k: ["tests/test_oracle.py"])
    # nothing refused: a record's split check reads git refs CI's checkout lacks (1b-3b-2-3 retro)
    monkeypatch.setattr(mutation, "check", lambda ref, root=None: [])
    monkeypatch.setattr(sys, "argv", ["mutation.py", *argv])
    if refused:
        with pytest.raises(SystemExit) as e:
            mutation.main()
        assert e.value.code == 2
        err = capsys.readouterr().err
        assert "narrow" in err and "--record" in err
    else:
        with pytest.raises(_PastTheRefusal):
            mutation.main()


def test_a_killed_runs_worktree_is_swept_a_running_one_kept(tmp_path, monkeypatch, capsys):
    """Retro 1b-3d-1: 2.4 GB of worktrees a killed run left (its `finally` never ran) sat in the
    temp dir while a record was refused for disk. A run holds its folder's lock while it lives
    (the kernel frees it on any death), so the next worktree sweeps every folder whose lock is
    free past a minute (mid-creation it may not be taken yet), and a lockless one past
    LOCKLESS_S: a run from code before the lock (main's pre-push) is kept that long (post-green
    audit: at 60 s it would have been deleted mid-run)."""
    import fcntl
    import time

    from scripts import mutation
    names = ("analystai-mutation-live", "analystai-mutation-dead", "analystai-mutation-old",
             "analystai-mutation-new", "analystai-mutation-unlocked-run")
    live, dead, old, new, unlocked = (tmp_path / n for n in names)
    for d in (live, dead, old, new, unlocked):
        d.mkdir()
    for d in (live, dead):
        (d / mutation.LOCK).touch()
    held = open(live / mutation.LOCK)
    fcntl.flock(held, fcntl.LOCK_EX)
    # round 2: the 6 h is held from both sides (2 h, or 12 h, failed no test before)
    minutes, past = time.time() - 120, time.time() - 6 * 3600 - 60
    for d, t in ((live, minutes), (dead, minutes), (old, past), (unlocked, time.time() - 5.9 * 3600)):
        os.utime(d, (t, t))
    (new / mutation.LOCK).touch()   # a fresh folder's lock not yet taken: kept (review)
    young = tmp_path / "analystai-mutation-young"   # audit 3: a free lock at 30 s is still kept
    young.mkdir()
    (young / mutation.LOCK).touch()
    os.utime(young, (time.time() - 30, time.time() - 30))
    (tmp_path / "other-dir").mkdir()
    (tmp_path / "other-dir" / mutation.LOCK).touch()   # audit 4: an old folder not ours, its lock free:
    target = tmp_path / "other-dir" / "kept"           # only the prefix keeps the sweep off it
    # round 2: a symlinked folder is never followed (the link below points at `target`)
    target.mkdir()
    (target / mutation.LOCK).touch()
    os.utime(target, (past, past))
    os.utime(tmp_path / "other-dir", (past, past))   # after `kept` was made in it
    (tmp_path / "analystai-mutation-link").symlink_to(target)
    ran = []
    real_run = mutation.subprocess.run
    # audit 3: a prune that fails is no crash of the worktree that swept
    monkeypatch.setattr(mutation.subprocess, "run", lambda *a, **k: ran.append(a[0]) or real_run(["false"], **k))
    swept = mutation.sweep(tmp_path)
    held.close()
    assert sorted(p.name for p in swept) == ["analystai-mutation-dead", "analystai-mutation-old"]
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "analystai-mutation-link", "analystai-mutation-live", "analystai-mutation-new",
        "analystai-mutation-unlocked-run", "analystai-mutation-young", "other-dir"]
    assert target.is_dir() and "could not be removed" not in capsys.readouterr().err
    assert ran == [["git", "-C", str(mutation.ROOT), "worktree", "prune"]]   # round 2: was untested


def test_a_sweep_with_nothing_to_remove_is_silent_and_prunes_nothing(tmp_path, monkeypatch, capsys):
    """Post-green audit: an empty sweep that pruned and printed survived every test."""
    from scripts import mutation
    ran = []
    monkeypatch.setattr(mutation.subprocess, "run", lambda *a, **k: ran.append(a))
    assert mutation.sweep(tmp_path) == []
    assert ran == [] and capsys.readouterr().err == ""


def test_a_lock_that_cant_be_read_keeps_its_folder_and_says_so(tmp_path, capsys):
    """Post-green audit: a `.lock` that is a folder raised out of sweep and broke every worktree
    (suite.py, pre-push, plants, records)."""
    import time

    from scripts import mutation
    d = tmp_path / "analystai-mutation-odd"
    (d / mutation.LOCK).mkdir(parents=True)
    t = time.time() - 120
    os.utime(d, (t, t))
    assert mutation.sweep(tmp_path) == []
    assert d.is_dir() and "its lock can't be read" in capsys.readouterr().err


def test_a_folder_that_wont_go_is_said_never_counted(tmp_path, monkeypatch, capsys):
    import time

    from scripts import mutation
    d = tmp_path / "analystai-mutation-stuck"
    d.mkdir()
    (d / mutation.LOCK).touch()
    t = time.time() - 120
    os.utime(d, (t, t))
    monkeypatch.setattr(mutation.shutil, "rmtree", lambda *a, **k: None)
    assert mutation.sweep(tmp_path) == []
    assert "could not be removed" in capsys.readouterr().err


def test_status_reads_runs_and_removes_none(tmp_path, monkeypatch):
    """Post-green audit (h8): `--status` deleting a run's folder survived every test. A guard:
    status() never sweeps today, so this test was never red."""
    import time

    from scripts import mutation
    monkeypatch.setattr(mutation.tempfile, "tempdir", str(tmp_path))
    dead = tmp_path / "analystai-mutation-dead" / "mut" / "mutants"
    dead.mkdir(parents=True)
    (dead.parents[1] / mutation.LOCK).touch()
    t = time.time() - mutation.LOCKLESS_S - 60
    os.utime(dead.parents[1], (t, t))
    assert mutation.status() == 0
    assert dead.is_dir()


def test_a_folder_gone_mid_sweep_is_skipped(tmp_path, monkeypatch):
    """Review: a run's own exit removed its folder between the glob and the stat; the sweep
    crashed the next worktree. Gone at the stat, and (an old lockless folder) gone at the lock's open:
    neither is counted as swept."""
    import time

    from scripts import mutation
    gone = tmp_path / "analystai-mutation-gone"
    monkeypatch.setattr(mutation.Path, "glob", lambda self, pat: iter([gone]))
    monkeypatch.setattr(mutation.Path, "is_dir", lambda self: True)   # there at the glob, gone at the stat
    assert mutation.sweep(tmp_path) == []
    monkeypatch.undo()
    late = tmp_path / "analystai-mutation-late"
    late.mkdir()
    t = time.time() - mutation.LOCKLESS_S - 60
    os.utime(late, (t, t))
    monkeypatch.setattr(mutation.Path, "exists", lambda self: False)   # gone after the stat
    assert mutation.sweep(tmp_path) == []


def test_a_worktree_sweeps_first_and_holds_its_lock_while_it_lives(tmp_path, monkeypatch):
    """Review: no test reached the sweep inside worktree(), the retro's fix itself."""
    import time

    if not _IN_GIT:
        pytest.skip("a worktree needs a checkout")
    from scripts import mutation
    monkeypatch.setattr(mutation.tempfile, "tempdir", str(tmp_path))
    dead = tmp_path / "analystai-mutation-dead"
    dead.mkdir()
    (dead / mutation.LOCK).touch()
    then = time.time() - 120
    os.utime(dead, (then, then))
    with mutation.worktree() as wt:
        assert not dead.exists()
        assert (wt.parent / mutation.LOCK).is_file()   # audit 4: a misnamed lock reads lockless, swept at 6 h
        os.utime(wt.parent, (then, then))   # past the minute: only its lock keeps it
        assert wt.parent not in mutation.sweep(tmp_path)
        assert wt.is_dir()


def test_a_worktree_is_refused_before_git_when_the_disk_cant_hold_it(tmp_path, monkeypatch):
    """P58-67 rec 4: the floor sat in mutation.py's main; a runner calling worktree() got none."""
    from scripts import mutation
    if _IN_GIT:   # the checkout's own bytes are counted, not WORKER_GB alone
        assert mutation.worktree_need_gb() > mutation.WORKER_GB + 0.1
    monkeypatch.setattr(mutation.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(mutation, "free_gb", lambda: 2.0)
    monkeypatch.setattr(mutation, "worktree_need_gb", lambda: 3.9)
    calls = []
    monkeypatch.setattr(mutation.subprocess, "run", lambda *a, **k: calls.append(a))
    with pytest.raises(SystemExit, match="2.0 GB free, a worktree and its tests need 3.9 GB"):
        with mutation.worktree():
            pass
    assert calls == []
    monkeypatch.setattr(mutation, "free_gb", lambda: 3.9)   # exactly the need: git runs, at ref

    def git(argv, **kw):
        calls.append(argv)
        raise RuntimeError("git")
    monkeypatch.setattr(mutation.subprocess, "run", git)
    with pytest.raises(RuntimeError, match="git"):
        with mutation.worktree("abc123"):
            pass
    assert calls[0][-1] == "abc123" and calls[0][3:6] == ["worktree", "add", "--detach"]


def test_a_plant_runs_its_tests_exactly_and_never_plants_on_a_red_head(tmp_path, monkeypatch):
    from contextlib import contextmanager

    from scripts import mutation
    wt = tmp_path / "w"
    (wt / "scripts").mkdir(parents=True)

    @contextmanager
    def fake_wt():
        (wt / "scripts/x.py").write_text("A = 1\n")
        yield wt
    monkeypatch.setattr(mutation, "worktree", fake_wt)
    seen = []
    codes = iter([0, 1, 0, 1, 1])
    monkeypatch.setattr(mutation.subprocess, "run", lambda cmd, **kw: seen.append((cmd, kw)) or
                        subprocess.CompletedProcess(cmd, next(codes), "1 passed\n", ""))
    head = [sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:warnings", mutation.basetemp(wt),
            "tests/t.py"]
    assert mutation._plant_run("scripts/x.py", "A = 1", "A = 2", ["tests/t.py"], None)[:2] == (
        0, "caught")
    assert [c for c, _ in seen] == [head, head] and seen[0][1]["cwd"] == wt
    seen.clear()
    mutation._plant_run("scripts/x.py", "A = 1", "A = 2", ["tests/t.py"], "k")
    assert [c for c, _ in seen] == [head + ["-k", "k"]] * 2
    seen.clear()
    assert mutation._plant_run("scripts/x.py", "A = 1", "A = 2", ["tests/t.py"], None)[0] == 2
    assert len(seen) == 1   # red without the plant: no planted run


@pytest.mark.skipif(not _IN_GIT, reason="reads this checkout's HEAD")
def test_check_takes_one_commit_from_anywhere_and_refuses_the_rest(tmp_path, monkeypatch,
                                                                   capsys):
    """PR #73's audit: an empty ref read the index and passed."""
    from scripts import mutation
    monkeypatch.chdir(tmp_path)   # no repo here: the ref is the checkout's
    monkeypatch.setattr(mutation, "check", lambda base: [])
    monkeypatch.setattr(sys, "argv", ["mutation.py", "--check", "HEAD"])
    assert mutation.main() == 0
    for bad in ("", "nope", "HEAD~1..HEAD"):
        monkeypatch.setattr(sys, "argv", ["mutation.py", "--check", bad])
        assert mutation.main() == 2
        assert capsys.readouterr().err == f"pre-push: --check {bad!r} names no commit\n"


def test_a_worktrees_need_is_heads_blobs_and_a_submodule_counts_none(monkeypatch):
    from scripts import mutation
    out = ("100644 blob 1a\t   1024\tREADME\n160000 commit 2b\t      -\tsub\n"
           "100755 blob 3c\t   2048\tscripts/x.sh\n").replace("\t", " ", 2)
    monkeypatch.setattr(mutation.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(
        a[0], 0, out, ""))
    mutation.worktree_need_gb.cache_clear()
    try:
        assert mutation.worktree_need_gb() == 3072 / 2**30 + mutation.WORKER_GB
    finally:
        mutation.worktree_need_gb.cache_clear()


def test_the_preflight_and_mutmut_run_exactly_in_their_tree(tmp_path, monkeypatch):
    from scripts import mutation
    seen = []
    monkeypatch.setattr(mutation.subprocess, "run", lambda cmd, **kw: seen.append((cmd, kw)) or
                        subprocess.CompletedProcess(cmd, 1, "FAILED tests/a.py::t\n", ""))
    monkeypatch.setattr(mutation, "killed_beside", lambda started: "")
    monkeypatch.delattr(mutation.os, "sched_getaffinity", raising=False)
    wt = tmp_path / "w"
    wt.mkdir()
    for cpus, n in ((None, "1"), (3, "3"), (20, "8")):
        monkeypatch.setattr(mutation.os, "cpu_count", lambda c=cpus: c)
        assert mutation.preflight(["tests/a.py"], tmp_path, wt) == "FAILED tests/a.py::t"
        cmd, kw = seen.pop()
        assert cmd == [sys.executable, "-m", "pytest", "-q", "-n", n, "-p", "no:cacheprovider",
                       "-rf", "--durations=0", mutation.basetemp(wt), "tests/a.py"]
        assert kw["cwd"] == tmp_path and kw["env"]["PYTEST_DEBUG_TEMPROOT"] == str(tmp_path / "tmp")
    mutation.preflight(["tests/a.py"], wt, None)   # no worktree: the tree it runs in
    cmd, kw = seen.pop()
    assert mutation.basetemp(wt) in cmd and kw["env"]["PYTEST_DEBUG_TEMPROOT"] == str(tmp_path / "tmp")
    mutation.run_mutants(wt, ["scripts.x*"], {"duration_by_test": {"t": 0.1}}, False)
    cmd, kw = seen.pop()
    assert cmd == [str(mutation.ROOT / ".venv/bin/mutmut"), "run", "scripts.x*"] and kw["cwd"] == wt


def _runs_in_worktree(tree):
    """Each subprocess.run/Popen with a cwd= that starts pytest or mutmut: (call, its argv node)."""
    import ast
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        names = {t.id: n.value for n in ast.walk(fn) if isinstance(n, ast.Assign)
                 for t in n.targets if isinstance(t, ast.Name)}
        for c in ast.walk(fn):
            if not (isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute)
                    and c.func.attr in ("run", "Popen") and c.args
                    and any(k.arg == "cwd" for k in c.keywords)):
                continue
            argv = c.args[0]
            argv = names.get(argv.id, argv) if isinstance(argv, ast.Name) else argv
            words = {n.value for n in ast.walk(argv) if isinstance(n, ast.Constant)
                     and isinstance(n.value, str)}
            if "pytest" in words or any(w.endswith("bin/mutmut") for w in words):
                yield c, argv, "pytest" in words


def test_every_pytest_or_mutmut_a_runner_starts_in_a_worktree_keeps_its_temp_beside_it():
    """P58-67 rec 4: pytest's shared temp root held 43 GB, each killed session's folder locked
    for 3 days. Every runner's tests write beside their worktree (in_worktree's pytest temp root) and pytest
    gets basetemp(), or a new runner fills the disk again."""
    import ast
    seen, bad = 0, []
    for f in sorted((ROOT / "scripts").glob("*.py")):
        for c, argv, is_pytest in _runs_in_worktree(ast.parse(f.read_text())):
            seen += 1
            env = next((k.value for k in c.keywords if k.arg == "env"), None)
            calls = {n.func.id for n in ast.walk(argv) if isinstance(n, ast.Call)
                     and isinstance(n.func, ast.Name)}
            if not (isinstance(env, ast.Call) and getattr(env.func, "id", "") == "in_worktree"):
                bad.append(f"{f.name}:{c.lineno} env")
            if is_pytest and "basetemp" not in calls:
                bad.append(f"{f.name}:{c.lineno} basetemp")
    assert seen >= 7 and bad == [], (seen, bad)


@pytest.mark.parametrize("argv0, kept", [("/repo/.venv/bin/mutmut", False),
                                         ("/repo/.venv/bin/pytest", True), ("-c", True)])
def test_a_reader_child_never_reruns_mutmuts_script(argv0, kept):
    """1b-3d-2's record died in mutmut's clean run: a reader child re-ran `__main__.__file__`
    (mutmut's script) from a test's chdir'd cwd, where mutmut found no config. Only mutmut's is
    dropped: pytest's own main and an xdist worker's keep theirs."""
    from types import SimpleNamespace

    from tests.conftest import _without_launcher_main
    main = SimpleNamespace(__file__=argv0)
    _without_launcher_main(argv0, main)
    assert hasattr(main, "__file__") is kept
