# Part 1b-3d-1 retro: proof (2026-12-21, branch `5.8c-1b-3d-1-retro`)

| item | claim | proof |
|---|---|---|
| 1 | a killed run's worktree folders are swept by the next worktree (a live run's lock keeps its own); Step 0 says the disk short of a record | [live.txt](live.txt), [red.txt](red.txt) |
| 2 | the AWS host gives a branch clone its `main`; `scripts/aws_record.sh` runs a whole record and always terminates the host and revokes only its own ssh rule | [red.txt](red.txt); fake aws/ssh/scp/curl drive: the usage refusal and each refusal before a launch, a TERM or HUP (and a second TERM or HUP in cleanup, which runs once), the deadline, 10 missed polls in a row (a good poll resets them), a stopped host, a throttled state read (not a stop), an empty exit code, no ssh, a failed install, terminate or revoke, a cut launch; the bundle carries `main`. A `set -e` exit is driven once (a failed cloud-init); the others (a failed `aws ec2 wait`, bundle, gate copy) take the same EXIT trap and are not driven one by one. Not run live: it spends. INT's trap is not driven (a background launch may ignore INT); it is TERM's with another code |
| 3 | reviewers read every entry point (CLI flags too) and an empty set; every review fix, minors too, gets a red test and a plant; a claim names what its check reads | CODING_STANDARDS.md (Readers, Guards); `test_every_message_aws_record_says_is_a_test_here` ($0: each stderr message of aws_record.sh, usage too, is in its test file; it reads messages only, so silent guards have their own tests) |
| 4 | the post-green audit re-runs every quoted command at HEAD | the audit's memory note (outside the repo) |
| all | every plant caught, both audits' holdouts (a1-a8, b1-b7) among them | [plants.txt](plants.txt) |

Until this merges, a run from code without the lock (main's pre-push, `suite.py`) leaves a lockless
folder; the sweep keeps one for 6 h, so only a lockless run longer than that could be swept.

No GATED function changed (`mutation.py --check main` exit 0). Item 5 of the retro (the CA temp
file in `sql_connector.py`, GATED) rides slice 2's record (the handoff).

Left for the handoff (the second audit's minors): run.sh writes `<log>.rc` in place, so a poll can
read it empty in the instant between create and write (read as "no exit code", the host still
ended); a TERM waits for the foreground ssh/scp (up to its timeout) before cleanup; two records
from one IP share one ssh rule, and the first to end revokes it; a launch cut within seconds may be
missed by the tag lookup (eventually consistent): the host's own 10 h timer ends it.

## Tests changed

- `tests/test_aws_host.py::test_a_term_mid_run_still_ends_the_host` renamed `test_a_signal_mid_run_still_ends_the_host_once` and parametrized over TERM/HUP pairs: stronger, it now counts terminate and revoke as exactly once and drives HUP (plants b3, b9, b10)
- `tests/test_aws_host.py::test_every_way_aws_record_stops_is_a_test_here` renamed `test_every_message_aws_record_says_is_a_test_here`: the old name claimed more than it reads (messages); it now reads `usage:` too and needs 13 messages, not 12
- `tests/test_mutation_script.py::test_a_killed_runs_worktree_is_swept_a_running_one_kept`: times are absolute (6 h ± a margin, not LOCKLESS_S-relative), and it adds a symlinked folder and the prune call; stronger (plants b1, b2, b2', b5)

- `tests/test_aws_host.py::test_a_remote_run_returns_at_once_and_arms_the_stop_timer` (body changed): the job runs 8 s, not 2, so a launch that waits is told from one that doesn't by 4 s, not 0.5 s; pre-push's load pushed an honest launch past 1.5 s three times this session
- `tests/test_aws_host.py::test_a_remote_run_returns_at_once_and_arms_the_stop_timer` (check changed): the bound is 4 s, not 1.5, against an 8 s job; not weaker: plant t1 (the launch made to wait) is still caught (plants.txt)
