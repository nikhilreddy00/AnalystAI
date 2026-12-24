"""scripts/ci_run.py: after `gh pr create` or a push, a CI run must exist for the PR's head commit
(2-tools retro: GitHub dropped PR #67's `opened` event, no CI for ~40 min). None within the wait →
the PR is closed and reopened once; still none → exit 1, said. Only an open PR is touched."""
import json

import pytest

from scripts import ci_run


def _gh(runs_seen: list[int], state: str = "OPEN", fail: str | None = None):
    """A fake `gh`: each runs query answers the next count in `runs_seen` (the last repeats);
    `fail` names a `pr` verb that fails."""
    calls = []

    def run(*args: str) -> str:
        calls.append(args)
        if args[:2] == ("pr", fail):
            raise ci_run.GhFailed(f"gh pr {fail}: HTTP 403")
        if args[:2] == ("pr", "view"):
            return json.dumps({"headRefOid": "abc123", "state": state})
        if args[0] == "api":
            n = runs_seen.pop(0) if len(runs_seen) > 1 else runs_seen[0]
            return json.dumps({"total_count": n})
        return ""
    return run, calls


@pytest.fixture
def slept():
    return []


def test_a_run_already_there_is_said_and_nothing_is_reopened(slept, capsys):
    run, calls = _gh([1])
    assert ci_run.ensure("68", run=run, sleep=slept.append) == 0
    assert ("api", "repos/{owner}/{repo}/actions/runs?head_sha=abc123&event=pull_request") in calls
    assert not any(c[:2] in {("pr", "close"), ("pr", "reopen")} for c in calls)
    assert slept == [] and "a CI run exists for abc123 (PR #68)" in capsys.readouterr().out


def test_no_run_within_the_wait_closes_and_reopens_the_pr_once(slept, capsys):
    run, calls = _gh([0] * ci_run.POLLS + [2])
    assert ci_run.ensure("68", run=run, sleep=slept.append) == 0
    assert [c[:2] for c in calls if c[0] == "pr" and c[1] != "view"] == [("pr", "close"), ("pr", "reopen")]
    assert slept == [ci_run.WAIT_S] * (ci_run.POLLS - 1)   # the 3 min wait, never a tight loop
    assert "after the reopen" in capsys.readouterr().out


def test_still_no_run_after_the_reopen_fails_and_says_so(slept, capsys):
    run, calls = _gh([0])
    assert ci_run.ensure("68", run=run, sleep=slept.append) == 1
    assert "no CI run for abc123" in capsys.readouterr().err
    assert sum(c[:2] == ("pr", "reopen") for c in calls) == 1   # once, never a loop
    assert slept == [ci_run.WAIT_S] * (ci_run.POLLS - 1) * 2


@pytest.mark.parametrize("state", ["MERGED", "CLOSED"])
def test_a_pr_not_open_is_never_closed_or_reopened(slept, capsys, state):
    """Review: a PR the user closed on purpose would have been reopened."""
    run, calls = _gh([0], state=state)
    assert ci_run.ensure("68", run=run, sleep=slept.append) == 2
    assert [c for c in calls if c[0] != "pr" or c[1] != "view"] == []
    assert f"is {state}" in capsys.readouterr().err


def test_a_failed_reopen_says_the_pr_is_left_closed(slept, capsys):
    """Review: a close that worked and a reopen that failed left the PR closed behind a traceback."""
    run, _ = _gh([0], fail="reopen")
    assert ci_run.ensure("68", run=run, sleep=slept.append) == 2
    err = capsys.readouterr().err
    assert "PR #68 is CLOSED and its reopen failed: reopen it by hand" in err and "HTTP 403" in err


def test_gh_failing_or_answering_garbage_is_said_never_read_as_no_run(slept, capsys):
    def broken(*args: str) -> str:
        raise ci_run.GhFailed("gh pr view 68: not logged in")
    assert ci_run.ensure("68", run=broken, sleep=slept.append) == 2
    assert "can't ask GitHub: gh pr view 68: not logged in" in capsys.readouterr().err
    assert ci_run.ensure("68", run=lambda *a: "<html>", sleep=slept.append) == 2


# Retro 1b-3d-2-mutants: CI's end was read by a loop written by hand, three times in PR #73 (one
# died on a bad ref). `--wait` reads GitHub's own rollup (the latest check per name, so a run a
# reopen cancelled isn't counted) until nothing is pending; 0 only when every check passed.
def _checks(*polls: list, heads: tuple = ("abc123",)):
    """A fake gh: each `pr checks` answers the next poll (the last repeats), `[]` meaning gh's "no
    checks reported" (exit 1, nothing on stdout); each `pr view` the next head."""
    polls, heads, calls = list(polls), list(heads), []

    def run(*args: str) -> str:
        calls.append(args)
        if args[:2] == ("pr", "view"):
            return json.dumps({"headRefOid": heads.pop(0) if len(heads) > 1 else heads[0], "state": "OPEN"})
        got = polls.pop(0) if len(polls) > 1 else polls[0]
        if not got:
            raise ci_run.GhFailed("gh pr checks 68: no checks reported on the 'part' branch")
        return json.dumps([{"name": n, "bucket": b} for n, b in got])
    return run, calls


PASSED = [("backend (0)", "pass"), ("evals", "skipping"), ("zero-suites", "pass")]


def test_wait_returns_green_only_when_nothing_is_pending_and_every_check_passed(slept, capsys):
    run, calls = _checks([], [("backend (0)", "pending"), ("evals", "skipping")], PASSED)
    assert ci_run.wait("68", run=run, sleep=slept.append) == 0
    assert slept == [ci_run.WAIT_POLL_S] * 2   # no checks yet, then one pending: each waited
    assert ("pr", "checks", "68", "--json", "name,bucket") in calls
    out = capsys.readouterr().out
    assert "evals: skipping" in out and "ci_run: CI green for abc123 (PR #68)" in out


@pytest.mark.parametrize("bucket, said", [("fail", "failed: zero-suites"),
                                          ("cancel", "cancelled: zero-suites")])
def test_wait_is_red_on_a_failed_or_cancelled_check_and_names_it(slept, capsys, bucket, said):
    run, _ = _checks([("backend (0)", "pass"), ("zero-suites", bucket)])
    assert ci_run.wait("68", run=run, sleep=slept.append) == 1
    assert f"ci_run: {said}" in capsys.readouterr().err and slept == []


def test_wait_is_red_when_the_head_moves_or_the_hour_runs_out(slept, capsys):
    run, _ = _checks([("backend (0)", "pending")], heads=("abc123", "abc123", "def456"))
    assert ci_run.wait("68", run=run, sleep=slept.append) == 1
    assert "PR #68's head moved abc123 → def456" in capsys.readouterr().err
    ticks = iter(range(0, 10 ** 6, ci_run.WAIT_POLL_S))
    run, _ = _checks([("backend (0)", "pending")])
    assert ci_run.wait("68", run=run, sleep=lambda s: None, clock=lambda: next(ticks)) == 1
    assert "still pending after 60 min: backend (0)" in capsys.readouterr().err


def test_gh_pr_checks_list_is_read_whatever_its_exit_and_anything_else_failing_is_said(monkeypatch):
    """gh exits 8 while a check is pending and 1 on a failure, the JSON still on stdout."""
    import subprocess
    for rc, out, err in ((8, '[{"name":"a","bucket":"pending"}]', ""), (1, "", "no checks reported"),
                         (1, '{"message":"Not Found"}', "HTTP 404")):
        monkeypatch.setattr(subprocess, "run", lambda *a, rc=rc, out=out, err=err, **k:
                            subprocess.CompletedProcess(a, rc, out, err))
        if out.startswith("["):
            assert ci_run._gh("pr", "checks", "68") == out
        else:
            with pytest.raises(ci_run.GhFailed, match=err):
                ci_run._gh("pr", "checks", "68")


def test_wait_says_a_gh_failure_and_main_waits_only_after_a_run_exists(slept, capsys, monkeypatch):
    def broken(*args: str) -> str:
        raise ci_run.GhFailed("gh pr view 68: not logged in")
    assert ci_run.wait("68", run=broken, sleep=slept.append) == 2
    assert "can't ask GitHub: gh pr view 68: not logged in" in capsys.readouterr().err
    seen = []
    monkeypatch.setattr(ci_run, "wait", lambda pr: seen.append(pr) or 0)
    for code in (0, 1):
        monkeypatch.setattr(ci_run, "ensure", lambda pr, code=code: code)
        assert ci_run.main(["68", "--wait"]) == code and ci_run.main(["68"]) == code
    assert seen == ["68"]   # once: after ensure's 0, and only with --wait
    for bad in ([], ["x"], ["68", "--wat"], ["68", "--wait", "1"]):
        with pytest.raises(SystemExit, match="usage"):
            ci_run.main(bad)
