# Part 1b-3d-1 retro: proof (2026-12-21, branch `5.8c-1b-3d-1-retro`)

| item | claim | proof |
|---|---|---|
| 1 | a killed run's worktree folders are swept by the next worktree (a live run's lock keeps its own); Step 0 says the disk short of a record | [live.txt](live.txt), [red.txt](red.txt) |
| 2 | the AWS host gives a branch clone its `main`; `scripts/aws_record.sh` runs a whole record and always terminates the host and revokes only its own ssh rule | [red.txt](red.txt); fake aws/ssh/scp/curl drive every way it stops: each refusal before a launch, a TERM (and a second in cleanup), the deadline, 10 missed polls, a stopped host, a throttled state read (not a stop), an empty exit code, no ssh, a failed install, terminate or revoke, a cut launch. Not run live: it spends. INT's trap is not driven (a background launch may ignore INT); it is TERM's with another code |
| 3 | reviewers read every entry point (CLI flags too) and an empty set; every review fix, minors too, gets a red test and a plant | CODING_STANDARDS.md (Readers, Guards); `test_every_way_aws_record_stops_is_a_test_here` ($0: each stderr message of aws_record.sh is in its test file) |
| 4 | the post-green audit re-runs every quoted command at HEAD | the audit's memory note (outside the repo) |
| all | 39 of 39 plants caught, the audit's 8 holdouts (a1-a8) among them | [plants.txt](plants.txt) |

Until this merges, a run from code without the lock (main's pre-push, `suite.py`) leaves a lockless
folder; the sweep keeps one for 6 h, so only a lockless run longer than that could be swept.

No GATED function changed (`mutation.py --check main` exit 0). Item 5 of the retro (the CA temp
file in `sql_connector.py`, GATED) rides slice 2's record (the handoff).

## Tests changed

- `tests/test_aws_host.py::test_a_remote_run_returns_at_once_and_arms_the_stop_timer` (body changed): the job runs 8 s, not 2, so a launch that waits is told from one that doesn't by 4 s, not 0.5 s; pre-push's load pushed an honest launch past 1.5 s three times this session
- `tests/test_aws_host.py::test_a_remote_run_returns_at_once_and_arms_the_stop_timer` (check changed): the bound is 4 s, not 1.5, against an 8 s job; not weaker: plant t1 (the launch made to wait) is still caught (plants.txt)
