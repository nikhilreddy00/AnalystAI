"""scripts/suite.py (retro Domain 8): run from a linked worktree it linked that worktree's .venv and
reported 371 failures that weren't there; it refuses, and names the main checkout."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import suite
from scripts.mutation import ROOT, worktree

LINKED = suite.linked_worktree   # the real one, for the two tests about worktrees


@pytest.fixture(autouse=True)
def _as_from_the_main_checkout(monkeypatch):
    """PR26-07 recurred (r2a, P58-83's test): `suite.main` refuses a linked worktree, and suite.py
    runs these tests in one, so a test of main passed in CI and the hook and failed every suite.py
    run. Every test here runs main as from the main checkout, wherever pytest runs."""
    monkeypatch.setattr(suite, "linked_worktree", lambda path: False)


def test_suite_main_runs_as_from_the_main_checkout_here(tmp_path):
    assert suite.linked_worktree(tmp_path) is False   # the fixture above is on, in every run


def test_only_this_file_calls_suite_main():
    """The fixture holds the class only here: a test of suite.main elsewhere reads where it runs."""
    import re
    calls = re.compile(r"\bsuite\.main\(|from scripts\.suite import [^\n]*\bmain\b")
    elsewhere = sorted(p.name for p in (ROOT / "tests").glob("test_*.py")
                       if p.name != "test_suite_script.py" and calls.search(p.read_text()))
    assert elsewhere == [], "call suite.main only in tests/test_suite_script.py (its autouse fixture)"


def test_the_main_checkout_is_no_linked_worktree():
    """The code's claim, from wherever the tests run: suite.py runs them in its own worktree, where
    ROOT is one (retro D7-19: asserting on ROOT made this red on every suite.py run)."""
    common = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                            capture_output=True, text=True, check=True).stdout.strip()
    assert LINKED(Path(common).parent) is False


# Scripts that run for minutes: each keeps its output in .live/ and stops at a time budget, one
# way (scripts/live.py; retro D7-19: suite.py logged, mutation.py's survivors scrolled away, and
# evals.snapshot text ran over an hour twice).
LONG_RUNNING = ("scripts/suite.py", "scripts/mutation.py", "scripts/domain_diff.py", "evals/snapshot.py")


def test_every_long_running_script_keeps_its_output_and_its_time():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    src = {p: (root / p).read_text() for p in LONG_RUNNING}
    assert [p for p, s in src.items() if "from scripts.live import live" not in s or ' live("' not in s] == []


def test_a_script_over_its_budget_stops_and_its_output_is_kept(monkeypatch, capsys):
    import time

    import pytest

    from scripts.live import live
    monkeypatch.setenv("LIVE_MAX_MINUTES", "0.02")   # ~1 s
    with pytest.raises(SystemExit) as stop:
        with live("budget-test", minutes=30) as log:
            print("written before the stop")
            time.sleep(5)
    assert stop.value.code == 3 and "written before the stop" in log.read_text()
    log.unlink()


def test_a_run_ends_on_its_result_so_a_tail_shows_it(capsys):
    """Retro 1b-v-1: a run said only where its log was; a quiet success (`mutation.py --check`)
    and a `| tail` left no result to read. The last line says how it ended."""
    import pytest

    from scripts.live import live
    with live("result-test", minutes=1) as log:
        print("work")
    assert capsys.readouterr().out.splitlines()[-1] == f"result-test: exit 0 (log {log})"
    assert log.read_text().splitlines()[-1] == f"result-test: exit 0 (log {log})"
    with pytest.raises(SystemExit):
        with live("result-test", minutes=1) as log2:
            raise SystemExit(4)
    assert capsys.readouterr().out.splitlines()[-1] == f"result-test: exit 4 (log {log2})"
    with pytest.raises(ValueError, match="a crash"):
        with live("result-test", minutes=1) as log3:
            raise ValueError("a crash")
    assert capsys.readouterr().out.splitlines()[-1] == f"result-test: exit 1 (log {log3})"
    for p in {log, log2, log3}:   # one log a process: the three runs share it
        p.unlink()


def test_no_script_chooses_its_exit_after_its_live_block():
    """Retro 1b-v-1: mutation.py returned its code from inside `live()` and exited after it, so the
    run's last line said "exit 0" for a refused gate. An exit chosen after the block is unseen."""
    import ast
    late = []
    for path in [*ROOT.glob("scripts/*.py"), *ROOT.glob("evals/*.py")]:
        for node in ast.walk(ast.parse(path.read_text())):
            body = getattr(node, "body", None)
            if not isinstance(body, list):
                continue
            for i, stmt in enumerate(body):
                if isinstance(stmt, ast.With) and any("live(" in ast.unparse(it.context_expr) for it in stmt.items):
                    late += [f"{path.name}:{s.lineno}" for s in body[i + 1:] if "sys.exit" in ast.unparse(s)]
    assert late == []


def test_a_long_run_holds_the_mac_awake_beside_it_never_around_it(monkeypatch):
    """Retro 5.8c: macOS idle sleep paused a mutation run and its budget; wrapping the run in
    `caffeinate` (a SIP binary) stripped DYLD_LIBRARY_PATH, so the suite lost SQL Server's OpenSSL.
    live() starts caffeinate itself, watching this process, and stops it at the end."""
    import os
    import sys

    from scripts import live as live_mod
    started = []

    class Fake:
        def terminate(self):
            started.append("stopped")

    real = live_mod.subprocess.Popen

    def popen(cmd, **kw):   # git rev-parse still runs; caffeinate is recorded
        if cmd[0] != "caffeinate":
            return real(cmd, **kw)
        started.append(cmd)
        return Fake()

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(live_mod.subprocess, "Popen", popen)
    with live_mod.live("awake-test", minutes=1) as log:
        assert started == [["caffeinate", "-i", "-w", str(os.getpid())]]
    assert started[-1] == "stopped"
    log.unlink()


def test_a_run_whose_openssl_path_a_sip_binary_dropped_says_so_before_any_test(tmp_path):
    """P58-58 recurred (6c-fixes-1a-r2a): a mutation record wrapped in `caffeinate -i` lost
    DYLD_LIBRARY_PATH and its stats phase died as 'Failed to run pytest', nothing said why. The
    conftest now names the cause before any database is touched."""
    from tests.conftest import _stripped_dyld
    mssql = {"TEST_MSSQL_URL": "mssql+pyodbc://x"}
    assert "caffeinate" in _stripped_dyld(mssql, "darwin", tmp_path)
    assert _stripped_dyld({**mssql, "DYLD_LIBRARY_PATH": str(tmp_path)}, "darwin", tmp_path) is None
    assert _stripped_dyld(mssql, "linux", tmp_path) is None   # no DYLD there
    assert _stripped_dyld({}, "darwin", tmp_path) is None     # no SQL Server: nothing needs it
    assert _stripped_dyld(mssql, "darwin", tmp_path / "none") is None   # no Homebrew OpenSSL


def test_pytest_started_behind_a_sip_binary_runs_again_with_its_openssl_path(tmp_path):
    """P58-58 recurred twice more in 6c-fixes-1a (`env -u` before the suite; the pre-push hook's
    `#!/usr/bin/env bash`): each fix named one wrapper and the next wrapper stripped the path again.
    The conftest now puts it back and runs the same pytest again; only pytest's own main does (an
    xdist worker inherits it, an embedder such as mutmut would redo its work: it gets the words)."""
    from tests.conftest import _reexec_argv
    env = {"TEST_MSSQL_URL": "mssql+pyodbc://x"}
    py, args = "/venv/bin/python", ["-q", "tests/test_x.py"]
    for argv0, orig in (("/venv/bin/pytest", [py, "/venv/bin/pytest", *args]),
                        ("/x/site-packages/pytest/__main__.py", [py, "-X", "utf8", "-m", "pytest", *args])):
        assert _reexec_argv(env, "darwin", [argv0, *args], orig, tmp_path, py) == [py, *orig[1:]]
    for argv0 in ("-c", "/repo/scripts/mutation.py", "/venv/bin/mutmut"):   # xdist worker, embedders
        assert _reexec_argv(env, "darwin", [argv0, *args], [py, argv0, *args], tmp_path, py) is None
    pytest_main = ["/venv/bin/pytest", *args], [py, "/venv/bin/pytest", *args]
    assert _reexec_argv({**env, "AAI_DYLD_REEXEC": "1"}, "darwin", *pytest_main, tmp_path, py) is None
    assert _reexec_argv({**env, "DYLD_LIBRARY_PATH": "/x"}, "darwin", *pytest_main, tmp_path, py) is None
    assert _reexec_argv(env, "linux", *pytest_main, tmp_path, py) is None


@pytest.mark.skipif(not (sys.platform == "darwin" and os.environ.get("TEST_MSSQL_URL")
                         and Path("/opt/homebrew/opt/openssl@3/lib").is_dir()),
                    reason="macOS with the test SQL Server up (scripts/test_dbs.sh up) only")
def test_a_run_behind_a_sip_binary_reaches_sql_server_and_reports():
    """The whole path: `/usr/bin/env` (SIP) strips DYLD_LIBRARY_PATH, the conftest connects to SQL
    Server before any test, and the run's report reaches stdout (an exec while pytest captured
    fd 1 and 2 lost every line: red team probe)."""
    quick = "tests/test_suite_script.py::test_the_mutation_stats_phase_prints_pytests_own_output"
    from tests.conftest import nested_pytest_env
    run = subprocess.run(   # the URL on purpose: SQL Server is what it reaches (P58-85)
        ["/usr/bin/env", sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", quick],
        cwd=ROOT, capture_output=True, text=True, timeout=300,
        env=nested_pytest_env(TEST_MSSQL_URL=os.environ["TEST_MSSQL_URL"]))
    assert "1 passed" in run.stdout, run.stdout[-2000:] + run.stderr[-2000:]


def test_the_mutation_stats_phase_prints_pytests_own_output():
    """Its failure said 'Failed to run pytest with args …' and nothing of why (r2a: an hour to
    reproduce): mutmut's debug output for the stats phase, quiet for the mutants' runs."""
    from scripts.mutation import worktree_config
    text = "[tool.pytest.ini_options]\n\n[tool.mutmut]\n"
    assert "[tool.mutmut]\ndebug = true\n" in worktree_config(text, [], debug=True)
    assert "debug" not in worktree_config(text, [])


def test_the_suite_names_the_database_tests_it_cannot_run(monkeypatch):
    """Retro 5.8c Part 3: two failures only CI saw were database tests skipped locally."""
    for v in suite.DB_URLS:
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setenv("TEST_PG_URL", "postgresql://x")
    assert suite.missing_dbs() == [v for v in suite.DB_URLS if v != "TEST_PG_URL"]


def test_local_databases_run_the_images_ci_pins():
    """r2a: MCR removed the pinned SQL Server tag (2022-CU28, 404 from 12-05) and CI went red; a
    local container kept running the old image whatever the pin said. One pin, read twice: the
    script's images are CI's, and a container on another image is made again."""
    import re
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    script = (root / "scripts/test_dbs.sh").read_text()
    pins = dict(re.findall(r"^(MARIA|MSSQL)_IMAGE=(\S+)", script, re.M))
    ci = re.findall(r"^\s+image: (\S+)", (root / ".github/workflows/ci.yml").read_text(), re.M)
    assert set(pins) == {"MARIA", "MSSQL"} and set(pins.values()) <= set(ci)
    assert 'repin aai-mariadb "$MARIA_IMAGE"' in script and 'repin aai-mssql "$MSSQL_IMAGE"' in script


def test_a_crash_leaves_its_traceback_in_the_log():
    """Review of this PR: the streams were restored before the uncaught error printed, so the
    one line a reader of .live/ needs was missing."""
    import pytest

    from scripts.live import live
    with pytest.raises(KeyError):
        with live("crash-test", minutes=1) as log:
            raise KeyError("the column a run could not find")
    assert "the column a run could not find" in log.read_text() and "Traceback" in log.read_text()
    log.unlink()


def test_a_red_suite_names_a_test_database_killed_beside_it(monkeypatch, tmp_path, capsys):
    """P58-83: a red run says when the kernel OOM-killed a test database during it."""
    from contextlib import contextmanager, nullcontext

    made = []

    @contextmanager
    def wt():
        (w := tmp_path / f"w{len(made)}" / "mut").mkdir(parents=True)
        made.append(w)
        yield w

    class Red:
        stdout = iter(["1 failed\n"])

        def wait(self):
            return 1

        def poll(self):
            return 1
    monkeypatch.setattr(suite, "worktree", wt)
    monkeypatch.setattr(suite, "live", lambda *a, **k: nullcontext())
    real = suite.subprocess.Popen   # git's own calls go through it too (subprocess.run)
    seen = []
    monkeypatch.setattr(suite.subprocess, "Popen", lambda argv, **k: (
        seen.append((argv, k)) or Red()) if "pytest" in argv else real(argv, **k))
    monkeypatch.setattr(suite, "killed_beside", lambda since: "aai-mssql OOM-killed (P58-83)")
    assert suite.main([]) == 1
    assert "aai-mssql OOM-killed (P58-83)" in capsys.readouterr().out
    # its pytest, exactly: the default options, or the ones given in their place
    assert suite.main(["-x", "tests/test_a.py"]) == 1
    for (argv, k), w, opts in zip(seen, made, (["-q", "-n", "8", "-rxfE"], ["-x", "tests/test_a.py"])):
        assert argv == [str(suite.ROOT / ".venv/bin/python"), "-m", "pytest", suite.basetemp(w),
                        *opts] and k["cwd"] == w, argv


def test_a_linked_worktree_is_refused_with_the_main_checkout_named(monkeypatch, capsys):
    monkeypatch.setattr(suite, "linked_worktree", LINKED)   # the refusal itself, unfaked
    with worktree() as wt:
        assert suite.linked_worktree(wt) is True
        monkeypatch.setattr(suite, "ROOT", wt)   # suite.py as it runs from that worktree
        assert suite.main([]) == 2
    assert "main checkout" in capsys.readouterr().err
