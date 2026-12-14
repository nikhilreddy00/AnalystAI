"""scripts/holdout.py: blind plants judged by name, and merged PR ranges (retro 1b-v-1). These clone
the repo: SOURCE_GUARDS in scripts/mutation.py."""
import difflib
import json
import re
import subprocess

from scripts.holdout import ROOT, judge, main, prs

HISTORY = "tests/test_evidence_history.py"
DROPPED = '    assert got[-1].startswith("no follows row:")\n'


def _diff(path: str, old: str, new: str) -> str:
    return "".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True), f"a/{path}", f"b/{path}"))


def _at(rev: str, path: str) -> str:
    return subprocess.run(["git", "-C", str(ROOT), "show", f"{rev}:{path}"], capture_output=True, text=True,
                          check=True).stdout


def test_each_plant_is_judged_by_its_name_alone(tmp_path, capsys):
    head = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"], capture_output=True, text=True,
                          check=True).stdout.strip()
    follows = _at(head, "docs/follows.md")
    row = _diff("docs/follows.md", follows, follows + "| holdout | — | feature |\n")
    source = _at(head, HISTORY)
    assert source.count(DROPPED) == 1
    (tmp_path / "01-dropped.patch").write_text(row + _diff(HISTORY, source, source.replace(DROPPED, "")))
    (tmp_path / "02-free.patch").write_text(row)
    expect = {"01-dropped.patch": [[f"{HISTORY}::test_merged_prs_the_rule_was_not_written_from_are_red",
                                    "check removed"]], "02-free.patch": []}
    (tmp_path / "expect.json").write_text(json.dumps(expect))
    assert main(["run", str(tmp_path), "--at", head]) == 0
    out = capsys.readouterr().out
    assert out.splitlines() == ["01: as expected (exit 1, 1 findings)", "02: as expected (exit 0, 0 findings)",
                                "holdout: 2/2 as expected"]
    assert "test_merged_prs" not in out   # blind: what a case tests is never printed
    expect["02-free.patch"] = [["tests/x.py::test_y", "check removed"]]   # a wrong expectation
    (tmp_path / "expect.json").write_text(json.dumps(expect))
    assert main(["run", str(tmp_path), "--at", head]) == 1
    assert "02: NOT as expected" in capsys.readouterr().out


def test_judge_wants_the_same_findings_and_red_exactly_when_any():
    assert judge(1, {("a::b", "check removed")}, [["a::b", "check removed"]])
    assert not judge(1, {("a::b", "check changed")}, [["a::b", "check removed"]])
    assert not judge(1, set(), [])        # red with nothing found: a crash, not a pass
    assert not judge(0, set(), [["a::b", "check removed"]])
    assert judge(0, set(), [])


def test_prs_lists_merged_ranges_newest_first():
    got = prs(3)
    assert len(got) == 3 and [n for n, _, _ in got] == sorted((n for n, _, _ in got), reverse=True)
    assert all(re.fullmatch(r"[0-9a-f]{7}", s) for _, b, h in got for s in (b, h))
    # PR #39: the range 1b-v-1 measured; the window reaches back to it however many merged since
    # (a fixed 15 dropped it once #54 merged)
    assert (39, "273e0c9", "7f20a5f") in prs(got[0][0] - 38)
