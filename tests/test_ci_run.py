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
def _checks(*polls, views: tuple = (("abc123", "OPEN"),)):
    """A fake gh: each `pr checks` answers the next poll (the last repeats), `[]` meaning gh's "no
    checks reported" (exit 1, nothing on stdout), an Exception raised; each `pr view` the next
    (head, state)."""
    polls, views, calls = list(polls), list(views), []

    def run(*args: str) -> str:
        calls.append(args)
        # wait's clock is the real one unless a test passes its own: a wrong wait spins it for
        # an hour (plants d10, r9 did); past 1000 calls it's a spin, failed at once (the
        # fake-clock hour is ~120)
        assert len(calls) < 1000, f"wait polled {len(calls)} times: it spins"
        if args[:2] == ("pr", "view"):
            head, state = views.pop(0) if len(views) > 1 else views[0]
            return json.dumps({"headRefOid": head, "state": state})
        got = polls.pop(0) if len(polls) > 1 else polls[0]
        if isinstance(got, Exception):
            raise got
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
                                          ("cancel", "cancelled: zero-suites"),
                                          ("neutral", "neutral: zero-suites")])   # one gh adds later
def test_wait_is_red_on_a_failed_or_cancelled_check_and_names_it(slept, capsys, bucket, said):
    run, _ = _checks([("backend (0)", "pass"), ("zero-suites", bucket)])
    assert ci_run.wait("68", run=run, sleep=slept.append) == 1
    got = capsys.readouterr()
    assert f"ci_run: {said}" in got.err and "CI green" not in got.out and slept == []


def test_wait_is_red_when_the_head_moves_or_the_hour_runs_out(slept, capsys):
    # a ticking clock: a missed head move is red in a second, never an hour's spin (plant d10)
    ticks = iter(range(0, 10 ** 6, ci_run.WAIT_POLL_S))
    run, _ = _checks([("backend (0)", "pending")],
                     views=(("abc123", "OPEN"), ("abc123", "OPEN"), ("def456", "OPEN")))
    assert ci_run.wait("68", run=run, sleep=slept.append, clock=lambda: next(ticks)) == 1
    assert "PR #68's head moved abc123 → def456" in capsys.readouterr().err
    # the sha ensure found, never a push landed between: red at once (review)
    run, _ = _checks(PASSED, views=(("def456", "OPEN"),))
    assert ci_run.wait("68", "abc123", run=run, sleep=slept.append) == 1
    assert "head moved abc123 → def456" in capsys.readouterr().err
    # closed or merged mid-wait: its green decides nothing (review)
    for state in ("MERGED", "CLOSED"):   # each, never only the merged one (post-green audit)
        run, _ = _checks(PASSED, views=(("abc123", state),))
        assert ci_run.wait("68", "abc123", run=run, sleep=slept.append) == 1
        assert f"PR #68 is {state}: nothing to wait on" in capsys.readouterr().err
    for poll, said in (([("backend (0)", "pending")], "backend (0)"), ([], "no checks reported")):
        ticks = iter(range(0, 10 ** 6, ci_run.WAIT_POLL_S))
        run, _, naps = *_checks(poll), []
        assert ci_run.wait("68", run=run, sleep=naps.append, clock=lambda: next(ticks)) == 1
        assert f"still pending after 60 min: {said}" in capsys.readouterr().err
        # the hour is the cap, never an extra poll past it: polls at 0, 60, …, 3600 s
        assert len(naps) == ci_run.WAIT_MAX_S // ci_run.WAIT_POLL_S - 1
    # a pr checks failure that isn't "no checks reported" is gh failing, never a wait (review)
    run, _ = _checks(ci_run.GhFailed("gh pr checks 68: HTTP 404"))
    assert ci_run.wait("68", run=run, sleep=slept.append) == 2
    assert "can't ask GitHub: gh pr checks 68: HTTP 404" in capsys.readouterr().err


def test_gh_pr_checks_list_is_read_whatever_its_exit_and_anything_else_failing_is_said(monkeypatch):
    """gh exits 8 while a check is pending and 1 on a failure, the JSON still on stdout. Only
    there: another call or exit with a list on stdout is gh failing (review: a cut list)."""
    import subprocess
    lst = '[{"name":"a","bucket":"pending"}]'
    for verb, rc, out, err, read in ((("pr", "view"), 0, '{"state":"OPEN"}', "", True),   # gh's 0
                                     (("pr", "checks"), 8, lst, "", True), (("pr", "checks"), 1, lst, "", True),
                                     (("pr", "checks"), 4, lst, "rate limit", False),
                                     (("pr", "view"), 1, lst, "auth", False),
                                     (("pr", "checks"), 1, "error: [HTTP 502]", "bad gateway", False),
                                     (("pr", "checks"), 1, "", "no checks reported", False),
                                     (("pr", "checks"), 1, '{"message":"Not Found"}', "HTTP 404", False)):
        monkeypatch.setattr(subprocess, "run", lambda *a, rc=rc, out=out, err=err, **k:
                            subprocess.CompletedProcess(a, rc, out, err))
        if read:
            assert ci_run._gh(*verb, "68") == out
        else:
            with pytest.raises(ci_run.GhFailed, match=err):
                ci_run._gh(*verb, "68")


def test_wait_says_a_gh_failure_and_main_waits_only_after_a_run_exists(slept, capsys, monkeypatch):
    def broken(*args: str) -> str:
        raise ci_run.GhFailed("gh pr view 68: not logged in")
    assert ci_run.wait("68", run=broken, sleep=slept.append) == 2
    assert "can't ask GitHub: gh pr view 68: not logged in" in capsys.readouterr().err
    # an answer of the wrong shape (a list where an object was asked) is gh failing, 2, never a
    # traceback's 1 read as red (post-green audit)
    assert ci_run.wait("68", run=lambda *a: "[]", sleep=slept.append) == 2
    assert "can't ask GitHub" in capsys.readouterr().err
    seen, ensure = [], ci_run.ensure
    monkeypatch.setattr(ci_run, "wait", lambda pr, sha: seen.append((pr, sha)) or 7)   # wait's own code
    for code in (0, 1):
        monkeypatch.setattr(ci_run, "ensure", lambda pr, found, code=code: found.update(sha="abc123") or code)
        assert ci_run.main(["68", "--wait"]) == (7 if code == 0 else code) and ci_run.main(["68"]) == code
    assert seen == [("68", "abc123")]   # once, on ensure's sha: after its 0, and only with --wait
    run, _ = _gh([1])
    found: dict = {}
    assert ensure("68", run=run, sleep=slept.append, found=found) == 0 and found == {"sha": "abc123"}
    for bad in ([], ["x"], ["68", "--wat"], ["68", "--wait", "1"]):
        with pytest.raises(SystemExit, match="usage"):
            ci_run.main(bad)


def test_the_script_exits_with_mains_code(tmp_path):
    """The shell (and a background wait) reads the process's exit, never main's return: a merged
    PR is 2 from the command line too (diff_mutants survivor: `sys.exit` dropped was exit 0)."""
    import os
    import subprocess
    import sys
    from pathlib import Path
    gh = tmp_path / "gh"
    gh.write_text("#!/bin/sh\necho '{\"headRefOid\": \"abc123\", \"state\": \"MERGED\"}'\n")
    gh.chmod(0o755)
    root = Path(ci_run.__file__).resolve().parents[1]
    got = subprocess.run([sys.executable, "scripts/ci_run.py", "68", "--wait"], cwd=root, text=True,
                         capture_output=True, env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"})
    assert got.returncode == 2 and "PR #68 is MERGED" in got.stderr, got
