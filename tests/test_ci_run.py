"""scripts/ci_run.py: after `gh pr create` or a push, a CI run must exist for the PR's head commit
(2-tools retro: GitHub dropped PR #67's `opened` event, no CI for ~40 min). None within the wait →
the PR is closed and reopened once; still none → exit 1, said."""
import json

from scripts import ci_run


def _gh(runs_seen: list[int]):
    """A fake `gh`: each runs query answers the next count in `runs_seen` (the last repeats)."""
    calls = []

    def run(*args: str) -> str:
        calls.append(args)
        if args[:2] == ("pr", "view"):
            return json.dumps({"headRefOid": "abc123"})
        if args[0] == "api":
            n = runs_seen.pop(0) if len(runs_seen) > 1 else runs_seen[0]
            return json.dumps({"total_count": n})
        return ""
    return run, calls


def _never_sleep(_s: float) -> None:
    pass


def test_a_run_already_there_is_said_and_nothing_is_reopened():
    run, calls = _gh([1])
    assert ci_run.ensure("68", run=run, sleep=_never_sleep) == 0
    assert ("api", "repos/{owner}/{repo}/actions/runs?head_sha=abc123") in calls
    assert not any(c[:2] in {("pr", "close"), ("pr", "reopen")} for c in calls)


def test_no_run_within_the_wait_closes_and_reopens_the_pr_once():
    run, calls = _gh([0] * ci_run.POLLS + [2])
    assert ci_run.ensure("68", run=run, sleep=_never_sleep) == 0
    assert [c[:2] for c in calls if c[0] == "pr" and c[1] != "view"] == [("pr", "close"), ("pr", "reopen")]


def test_still_no_run_after_the_reopen_fails_and_says_so(capsys):
    run, calls = _gh([0])
    assert ci_run.ensure("68", run=run, sleep=_never_sleep) == 1
    assert "no CI run for abc123" in capsys.readouterr().err
    assert sum(c[:2] == ("pr", "reopen") for c in calls) == 1   # once, never a loop
