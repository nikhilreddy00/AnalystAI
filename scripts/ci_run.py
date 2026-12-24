"""Check a CI run exists for a PR's head commit; run it after `gh pr create` and after every push.

    uv run python scripts/ci_run.py <pr>           # a run exists (~3 min at most)
    uv run python scripts/ci_run.py <pr> --wait    # ... and CI's end: 0 only when it is green

2-tools retro: GitHub dropped PR #67's `opened` event and no CI ran for ~40 min, unseen. This polls
for a `pull_request` run on the head SHA for up to POLLS × WAIT_S (3 min); with none, it closes and
reopens the PR once (a fresh `reopened` event) and polls again. Only an OPEN PR is touched. Exit 0
when a run exists, 1 when none came, 2 when it can't ask (gh failed, the PR isn't open).

--wait (retro 1b-3d-2-mutants: the end was read by hand-written loops, one died) then reads
`gh pr checks` every WAIT_POLL_S until nothing is pending, for up to WAIT_MAX_S: each check said;
0 when every one passed or was skipped, 1 on a failed or cancelled one, the head moving, or the
hour out; 2 when gh can't answer."""
import json
import subprocess
import sys
import time
from collections.abc import Callable

POLLS, WAIT_S = 12, 15   # 3 min each side of the reopen
WAIT_POLL_S, WAIT_MAX_S = 60, 3600   # CI takes 13–30 min


class GhFailed(Exception):
    pass


def _gh(*args: str) -> str:
    got = subprocess.run(["gh", *args], capture_output=True, text=True)
    # `pr checks` exits 8 while pending and 1 on a failure, its JSON list still on stdout; any
    # other call or exit is gh failing (review: a cut list from a rate limit read as the answer)
    if got.returncode and not (args[:2] == ("pr", "checks") and got.returncode in (1, 8)
                               and got.stdout.lstrip().startswith("[")):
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


def ensure(pr: str, *, run: Callable[..., str] = _gh, sleep: Callable[[float], None] = time.sleep,
           found: dict | None = None) -> int:
    """`found` gets the head sha whose run was found: --wait waits on that one, never a later push."""
    try:
        view = json.loads(run("pr", "view", pr, "--json", "headRefOid,state"))
        if view["state"] != "OPEN":
            print(f"ci_run: PR #{pr} is {view['state']}: nothing to check or reopen", file=sys.stderr)
            return 2
        sha = view["headRefOid"]
        if found is not None:
            found["sha"] = sha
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


def wait(pr: str, sha: str | None = None, *, run: Callable[..., str] = _gh,
         sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic) -> int:
    end = clock() + WAIT_MAX_S
    try:
        while True:
            view = json.loads(run("pr", "view", pr, "--json", "headRefOid,state"))
            head = view["headRefOid"]
            if (sha := sha or head) != head:
                print(f"ci_run: PR #{pr}'s head moved {sha[:12]} → {head[:12]}: wait on the new one",
                      file=sys.stderr)
                return 1
            if view["state"] != "OPEN":   # closed or merged mid-wait: its checks decide nothing
                print(f"ci_run: PR #{pr} is {view['state']}: nothing to wait on", file=sys.stderr)
                return 1
            try:
                checks = json.loads(run("pr", "checks", pr, "--json", "name,bucket"))
            except GhFailed as e:   # a run just made: its checks not reported yet
                if "no checks reported" not in str(e):
                    raise
                checks = []
            pending = [c["name"] for c in checks if c["bucket"] == "pending"]
            if checks and not pending:
                for c in checks:
                    print(f"  {c['name']}: {c['bucket']}")
                bad = [c for c in checks if c["bucket"] not in ("pass", "skipping")]
                for c in bad:
                    said = {"cancel": "cancelled", "fail": "failed"}.get(c["bucket"], c["bucket"])
                    print(f"ci_run: {said}: {c['name']}",
                          file=sys.stderr)
                if not bad:
                    print(f"ci_run: CI green for {sha[:12]} (PR #{pr})")
                return 1 if bad else 0
            if clock() >= end:
                print(f"ci_run: still pending after {WAIT_MAX_S // 60} min: "
                      f"{', '.join(pending) or 'no checks reported'}", file=sys.stderr)
                return 1
            sleep(WAIT_POLL_S)
    except (GhFailed, ValueError, KeyError, TypeError) as e:
        print(f"ci_run: can't ask GitHub: {e}", file=sys.stderr)
        return 2


def main(argv: list[str]) -> int:
    if not (len(argv) in (1, 2) and argv[0].isdigit() and argv[1:] in ([], ["--wait"])):
        sys.exit("usage: ci_run.py <pr number> [--wait]")
    found: dict = {}
    code = ensure(argv[0], found=found)
    return wait(argv[0], found["sha"]) if code == 0 and argv[1:] == ["--wait"] else code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
