"""Check a CI run exists for a PR's head commit; run it after `gh pr create` and after every push.

    uv run python scripts/ci_run.py <pr>

2-tools retro: GitHub dropped PR #67's `opened` event and no CI ran for ~40 min, unseen. This polls
for a run on the head SHA for up to POLLS × WAIT_S (3 min); with none, it closes and reopens the PR
once (a fresh `reopened` event) and polls again. Exit 0 when a run exists, 1 when none came."""
import json
import subprocess
import sys
import time
from collections.abc import Callable

POLLS, WAIT_S = 12, 15   # 3 min each side of the reopen


def _gh(*args: str) -> str:
    return subprocess.run(["gh", *args], capture_output=True, text=True, check=True).stdout


def _runs(sha: str, run: Callable[..., str]) -> int:
    return json.loads(run("api", f"repos/{{owner}}/{{repo}}/actions/runs?head_sha={sha}"))["total_count"]


def _wait(sha: str, run: Callable[..., str], sleep: Callable[[float], None]) -> bool:
    for i in range(POLLS):
        if _runs(sha, run):
            return True
        if i < POLLS - 1:
            sleep(WAIT_S)
    return False


def ensure(pr: str, *, run: Callable[..., str] = _gh, sleep: Callable[[float], None] = time.sleep) -> int:
    sha = json.loads(run("pr", "view", pr, "--json", "headRefOid"))["headRefOid"]
    if _wait(sha, run, sleep):
        print(f"ci_run: a CI run exists for {sha[:12]} (PR #{pr})")
        return 0
    print(f"ci_run: no run for {sha[:12]} after {POLLS * WAIT_S // 60} min: closing and reopening "
          f"PR #{pr}", flush=True)
    run("pr", "close", pr)
    run("pr", "reopen", pr)
    if _wait(sha, run, sleep):
        print(f"ci_run: a CI run exists for {sha[:12]} after the reopen (PR #{pr})")
        return 0
    print(f"ci_run: no CI run for {sha} after a reopen: look at GitHub Actions' status, then "
          f"push an empty commit or ask the user", file=sys.stderr)
    return 1


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: ci_run.py <pr number>")
    sys.exit(ensure(sys.argv[1]))
