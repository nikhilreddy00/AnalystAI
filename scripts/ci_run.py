"""Check a CI run exists for a PR's head commit; run it after `gh pr create` and after every push.

    uv run python scripts/ci_run.py <pr>

2-tools retro: GitHub dropped PR #67's `opened` event and no CI ran for ~40 min, unseen. This polls
for a `pull_request` run on the head SHA for up to POLLS × WAIT_S (3 min); with none, it closes and
reopens the PR once (a fresh `reopened` event) and polls again. Only an OPEN PR is touched. Exit 0
when a run exists, 1 when none came, 2 when it can't ask (gh failed, the PR isn't open)."""
import json
import subprocess
import sys
import time
from collections.abc import Callable

POLLS, WAIT_S = 12, 15   # 3 min each side of the reopen


class GhFailed(Exception):
    pass


def _gh(*args: str) -> str:
    got = subprocess.run(["gh", *args], capture_output=True, text=True)
    if got.returncode:
        raise GhFailed(f"gh {' '.join(args)}: {got.stderr.strip() or f'exit {got.returncode}'}")
    return got.stdout


def _runs(sha: str, run: Callable[..., str]) -> int:
    got = run("api", f"repos/{{owner}}/{{repo}}/actions/runs?head_sha={sha}&event=pull_request")
    return json.loads(got)["total_count"]


def _wait(sha: str, run: Callable[..., str], sleep: Callable[[float], None]) -> bool:
    for i in range(POLLS):
        if _runs(sha, run):
            return True
        if i < POLLS - 1:
            sleep(WAIT_S)
    return False


def ensure(pr: str, *, run: Callable[..., str] = _gh, sleep: Callable[[float], None] = time.sleep) -> int:
    try:
        view = json.loads(run("pr", "view", pr, "--json", "headRefOid,state"))
        if view["state"] != "OPEN":
            print(f"ci_run: PR #{pr} is {view['state']}: nothing to check or reopen", file=sys.stderr)
            return 2
        sha = view["headRefOid"]
        if _wait(sha, run, sleep):
            print(f"ci_run: a CI run exists for {sha[:12]} (PR #{pr})")
            return 0
        print(f"ci_run: no run for {sha[:12]} after {POLLS * WAIT_S // 60} min: closing and "
              f"reopening PR #{pr}", flush=True)
        run("pr", "close", pr)
        try:
            run("pr", "reopen", pr)
        except GhFailed as e:
            print(f"ci_run: PR #{pr} is CLOSED and its reopen failed: reopen it by hand ({e})",
                  file=sys.stderr)
            return 2
        if _wait(sha, run, sleep):
            print(f"ci_run: a CI run exists for {sha[:12]} after the reopen (PR #{pr})")
            return 0
    except (GhFailed, ValueError, KeyError) as e:   # ValueError: gh's answer wasn't JSON
        print(f"ci_run: can't ask GitHub: {e}", file=sys.stderr)
        return 2
    print(f"ci_run: no CI run for {sha} after a reopen: look at GitHub Actions' status, then "
          f"push an empty commit or ask the user", file=sys.stderr)
    return 1


if __name__ == "__main__":
    if len(sys.argv) != 2 or not sys.argv[1].isdigit():
        sys.exit("usage: ci_run.py <pr number>")
    sys.exit(ensure(sys.argv[1]))
