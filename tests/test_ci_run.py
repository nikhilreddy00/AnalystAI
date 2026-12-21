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
