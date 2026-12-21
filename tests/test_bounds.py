"""Part 2-tools, item 5 (P58-107, P58-55): every bound docs/measurements/bounds.json names is the
literal in its file, and sits at 2× its measurement or more. A bound sized in one environment
(the 300 s per-test bound, then 900 s at the nightly's 500 examples) failed in the next."""
import ast
import json
import re
import warnings

import pytest

from scripts.nightly import BOUNDS, durations, over_bound, unfinished

ROOT = BOUNDS.parents[2]
DATA = json.loads(BOUNDS.read_text())


@pytest.mark.parametrize("b", DATA["bounds"], ids=lambda b: b["name"])
def test_each_bound_is_its_literal_and_twice_its_measurement(b):
    found = re.findall(b["pattern"], (ROOT / b["file"]).read_text(), re.M)
    assert len(found) == b["count"], f"{b['file']}: {len(found)} matches, the entry says {b['count']}"
    assert {float(v) for v in found} == {b["value"]}, f"{b['file']} says {found}, the entry {b['value']}"
    assert b["source"].strip()
    if "pending" in b:   # a product bound waiting on the user: said, never silently passed
        assert b["pending"].strip()
        warnings.warn(f"{b['name']}: {b['value']} {b['unit']} unchecked, pending: {b['pending']}",
                      stacklevel=1)
        return
    assert b["value"] >= 2 * b["measured"], f"{b['name']}: {b['value']} under 2× {b['measured']}"


def test_every_test_a_bound_names_exists():
    """Review (2-tools): a renamed test leaves its old id in `by`, matches no logged call, and the
    bound reads as under 1 s on every nightly."""
    for b in DATA["bounds"]:
        for test in b.get("by", []):
            if test == "*":
                continue
            path, _, name = test.partition("::")
            defs = {n.name for n in ast.walk(ast.parse((ROOT / path).read_text()))
                    if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
            assert not name or name in defs, f"{b['name']}: no test {test}"


def test_every_named_measurement_file_exists():
    for ref in DATA["by_reference"]:
        assert (ROOT / ref["checked_by"]).is_file()
        path = ref["measured_in"].split(" ")[0]
        assert (ROOT / path).is_file(), path


def test_a_bound_under_twice_cis_recorded_call_is_named():
    """The Step 0 check (scripts/nightly.py) reads CI's `--durations` lines, gh's log prefix on."""
    log = ("backend (1)\tRun tests\t2026-12-19T10:00:00.1Z 12.50s call     tests/test_a.py::test_x\n"
           "backend (2)\tRun tests\t2026-12-19T10:00:00.2Z 4.00s call     tests/test_a.py::test_x\n"
           "backend (2)\tRun tests\t2026-12-19T10:00:00.3Z 3.00s setup    tests/test_b.py::test_y\n")
    calls = durations(log)
    assert calls == {"tests/test_a.py::test_x": 12.5}   # the longest call; setup isn't the call
    bounds = [{"name": "a", "value": 20, "unit": "s", "by": ["tests/test_a.py::test_x"]},
              {"name": "b", "value": 30, "unit": "s", "by": ["tests/test_a.py"]},
              {"name": "c", "value": 1.5, "unit": "s", "by": ["tests/test_b.py"]},   # absent: < 1 s
              {"name": "d", "value": 900, "unit": "s", "by": ["*"]},
              {"name": "e", "value": 30, "unit": "s"}]                              # no `by`
    assert over_bound(bounds, calls, every=calls) == ["a: 20 s is under 2× CI's 12.5 s",
                                                      "c: 1.5 s is under 2× CI's 1 s"]


def test_the_per_test_bound_reads_a_push_run_and_the_named_bounds_the_nightly():
    """1b-3d-1: Step 0 said pytest's 900 s was "under 2× CI's 4442.8 s", read off the nightly,
    whose property tests run under conftest's scaled bound. The "*" bound reads a push run's
    calls; a named bound still reads the nightly's (P58-107: the other environment)."""
    nightly = {"tests/test_properties.py::test_p3": 4442.8, "tests/test_a.py::test_x": 25.0}
    push = {"tests/test_properties.py::test_p3": 300.0, "tests/test_a.py::test_x": 5.0}
    bounds = [{"name": "per-test", "value": 900, "unit": "s", "by": ["*"]},
              {"name": "named", "value": 30, "unit": "s", "by": ["tests/test_a.py::test_x"]}]
    assert over_bound(bounds, nightly, every=push) == ["named: 30 s is under 2× CI's 25 s"]
    assert over_bound(bounds, push, every=nightly) == ["per-test: 900 s is under 2× CI's 4442.8 s"]


_DONE = "backend (0)\tRun tests\t2026-12-19T10:00:00Z ===== slowest durations =====\n"


def _log(secs: float) -> str:
    return _DONE + f"backend (0)\tRun tests\t2026-12-19T10:00:01Z {secs:.2f}s call     tests/test_p.py::t\n"


def _fake_gh(monkeypatch, tmp_path, logs: dict[str, str], push: str):
    """nightly's `gh`: one scheduled run "1" (finished), the push list `push` (JSON), each run's log."""
    import json as _json

    from scripts import nightly
    bounds = tmp_path / "bounds.json"
    bounds.write_text(_json.dumps({"bounds": [
        {"name": "per-test", "value": 900, "unit": "s", "by": ["*"]},
        {"name": "named", "value": 30, "unit": "s", "by": ["tests/test_p.py::t"]}]}))
    monkeypatch.setattr(nightly, "BOUNDS", bounds)
    monkeypatch.setattr(nightly, "_print_rate", lambda: None)
    asked = []

    def out(*a: str) -> str:
        asked.append(a)
        if a[:3] == ("gh", "run", "list"):
            return push if "push" in a else _json.dumps([{"databaseId": 1, "createdAt": "2026-12-20",
                                                          "conclusion": "success", "headSha": "abc"}])
        return logs.get(a[3], "") if a[:3] == ("gh", "run", "view") else ""
    monkeypatch.setattr(nightly, "_out", out)
    monkeypatch.setattr(nightly.sys, "argv", ["nightly.py"])
    return nightly, asked


def test_step_0_reads_the_per_test_bound_on_a_successful_push_run(monkeypatch, tmp_path, capsys):
    """Review (1b-3d-1): the wiring had no test, so swapped run ids, a dropped `--status success`
    or one cut log hiding the other's bounds all passed."""
    nightly, asked = _fake_gh(monkeypatch, tmp_path, {"1": _log(4442.8), "2": _log(10.0)},
                              '[{"databaseId": 2}]')
    nightly.main()
    out = capsys.readouterr().out
    assert any("push" in a and ("--status", "success") == a[a.index("--status"):a.index("--status") + 2]
               for a in asked if "--status" in a)
    assert "bounds: run 1: UNDER 2×:\n  named: 30 s is under 2× CI's 4442.8 s" in out
    assert "bounds: push run 2, the per-test bound: each at 2× CI's durations" in out


def test_a_push_run_unread_leaves_the_named_bounds_checked(monkeypatch, tmp_path, capsys):
    cut = "backend (1)\tRun tests\t2026-12-19T10:00:00Z collected 9 items\n" + _log(10.0)
    nightly, _ = _fake_gh(monkeypatch, tmp_path, {"1": _log(4442.8), "2": cut}, '[{"databaseId": 2}]')
    nightly.main()
    out = capsys.readouterr().out
    assert "bounds: run 2: backend (1) printed no durations (cut short): unchecked" in out
    assert "named: 30 s is under 2× CI's 4442.8 s" in out and "per-test bound:" not in out


def test_no_push_run_leaves_the_per_test_bound_unchecked_never_read_on_the_nightly(
        monkeypatch, tmp_path, capsys):
    nightly, _ = _fake_gh(monkeypatch, tmp_path, {"1": _log(4442.8)}, "[]")
    nightly.main()
    out = capsys.readouterr().out
    assert "no successful push run on main (or no --push): the per-test bound unchecked" in out
    assert "per-test: 900 s" not in out and "named: 30 s is under" in out


def test_bounds_on_one_run_never_reads_the_per_test_bound_on_it(monkeypatch, tmp_path, capsys):
    """Post-green audit: `--bounds <nightly>` passed the nightly as the push run too, so the 900 s
    false alarm came back by hand; the per-test bound reads only a `--push` run."""
    nightly, _ = _fake_gh(monkeypatch, tmp_path, {"1": _log(4442.8), "2": _log(10.0)}, "[]")
    monkeypatch.setattr(nightly.sys, "argv", ["nightly.py", "--bounds", "1"])
    nightly.main()
    out = capsys.readouterr().out
    assert "per-test: 900 s" not in out and "the per-test bound unchecked" in out
    monkeypatch.setattr(nightly.sys, "argv", ["nightly.py", "--bounds", "1", "--push", "2"])
    nightly.main()
    assert "bounds: push run 2, the per-test bound: each at 2× CI's durations" in capsys.readouterr().out


def test_step_0_says_the_disk_short_of_a_record(monkeypatch, tmp_path, capsys):
    from scripts.mutation import MIN_FREE_GB
    nightly, _ = _fake_gh(monkeypatch, tmp_path, {"1": _log(4442.8)}, "[]")
    assert nightly.disk_line(MIN_FREE_GB) == f"disk: {MIN_FREE_GB:.1f} GB free"
    assert "SHORT" in nightly.disk_line(MIN_FREE_GB - 0.1)
    asked = []
    monkeypatch.setattr(nightly.shutil, "disk_usage",
                        lambda p: asked.append(p) or type("U", (), {"free": 12.5 * 2**30})())
    nightly.main()
    assert "\ndisk: 12.5 GB free: SHORT" in capsys.readouterr().out
    assert asked == [nightly.tempfile.gettempdir()]   # the volume mutation.py asks of


def test_an_empty_bound_group_is_said_never_passed(monkeypatch, tmp_path, capsys):
    nightly, _ = _fake_gh(monkeypatch, tmp_path, {"1": _log(4442.8), "2": _log(10.0)}, "[]")
    nightly.BOUNDS.write_text('{"bounds": [{"name": "named", "value": 30, "unit": "s", "by": ["tests/test_p.py::t"]}]}')
    monkeypatch.setattr(nightly.sys, "argv", ["nightly.py", "--bounds", "1", "--push", "2"])
    nightly.main()
    out = capsys.readouterr().out
    assert "bounds: push run 2, the per-test bound: bounds.json names none to check" in out
    assert "each at 2×" not in out


def test_a_shard_that_printed_no_durations_is_said_unchecked():
    """Review (2-tools): a shard cut before pytest's summary leaves its tests out of the log, and
    a test out of the log reads as under 1 s: its bounds would pass unread."""
    done = "backend (0)\tRun tests\t2026-12-19T10:00:00Z ===== slowest durations =====\n"
    log = (done + "backend (0)\tRun tests\t2026-12-19T10:00:01Z 2.00s call     tests/test_a.py::t\n"
           "backend (1)\tRun tests\t2026-12-19T10:00:00Z collected 900 items\n"
           "frontend\tlint\t2026-12-19T10:00:00Z ok\n")
    assert unfinished(log) == ["backend (1)"]
    assert unfinished(done) == []
