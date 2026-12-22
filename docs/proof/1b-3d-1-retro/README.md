# Part 1b-3d-1 retro: proof (2026-12-21, branch `5.8c-1b-3d-1-retro`)

| item | claim | proof |
|---|---|---|
| 1 | a killed run's worktree folders are swept by the next worktree (a live run's lock keeps its own); Step 0 says the disk short of a record | [live.txt](live.txt), [red.txt](red.txt) |
| 2 | the AWS host gives a branch clone its `main`; `scripts/aws_record.sh` runs a whole record and always terminates the host and revokes only its own ssh rule | [red.txt](red.txt); fake aws/ssh/scp/curl drive: the usage refusal and each refusal before a launch, a TERM, HUP or INT (and a second in cleanup, which runs once), stdout and stderr dead (a closed `| tee` or terminal: cleanup still terminates and revokes), the deadline, exactly 10 missed polls in a row (a good poll resets them), run.sh's 600 min and the 37200 s deadline, a stopped host, a throttled, empty or `None` state read (not a stop), a tag lookup's `None`, an empty exit code, no ssh, a failed install, terminate or revoke, a cut launch; the bundle carries `main`. A `set -e` exit is driven once (a failed cloud-init); the others (a failed `aws ec2 wait`, bundle, gate copy) take the same EXIT trap and are not driven one by one. Not run live: it spends. INT is driven with SIGINT reset to default for the script under test (a background launch, of the script or of the suite, inherits INT ignored and bash can't trap it: stop a background record with TERM). Also held: the rule opened and revoked is this IP's port 22, the disk goes with the host, one tag per record, ssh's retries while the host boots, the wait between polls, and a cut launch ssh still bringing the log back |
| 3 | reviewers read every entry point (CLI flags too) and an empty set; every review fix, minors too, gets a red test and a plant; a claim names what its check reads | CODING_STANDARDS.md (Readers, Guards); `test_every_message_aws_record_says_is_a_test_here` ($0: each stderr message of aws_record.sh, usage too, is in its test file; it reads messages only, so silent guards have their own tests) |
| 4 | the post-green audit re-runs every quoted command at HEAD | the audit's memory note (outside the repo) |
| all | every plant caught, the three audits' holdouts (a1-a8, b1-b7, c1-c8) among them. Hand-picked plants cover only the lines someone picked: each audit found the next untested line. A generated plant for every line of the shell scripts is the structural fix, left to the handoff | [plants.txt](plants.txt) |

Until this merges, a run from code without the lock (main's pre-push, `suite.py`) leaves a lockless
folder; the sweep keeps one for 6 h, so only a lockless run longer than that could be swept.

No GATED function changed (`mutation.py --check main` exit 0). Item 5 of the retro (the CA temp
file in `sql_connector.py`, GATED) rides slice 2's record (the handoff).

Left for the handoff: generated plants for every line of `aws_record.sh` and `aws_host.sh`, so a
line no test holds is found by a tool, not by the next audit (P58-136 recurred three times in this
PR). The second audit's minors: run.sh writes `<log>.rc` in place, so a poll can
read it empty in the instant between create and write (read as "no exit code", the host still
ended); a TERM waits for the foreground ssh/scp (up to its timeout) before cleanup; two records
from one IP share one ssh rule, and the first to end revokes it; a launch cut within seconds may be
missed by the tag lookup (eventually consistent): the host's own 10 h timer ends it.

## Tests changed

- `tests/test_aws_host.py::test_a_signal_mid_run_still_ends_the_host_once` (fourth audit): its helper `_record` now starts the script with SIGINT at default (`preexec_fn`), and `sleep` is a logging fake. A suite run in the background handed it INT ignored, and the INT cases hung to the 60 s timeout. Not weaker: the INT cases still fail on c4, and the poll's waits are now asserted (d6)
- `tests/test_aws_host.py::test_a_record_that_fails_on_the_host_terminates_it_and_revokes_only_its_own_rule`: asserts the rule opened and revoked (port 22, this IP), `DeleteOnTermination=true` and a per-record tag; stronger (d1-d4)
- `tests/test_mutation_script.py::test_a_killed_runs_worktree_is_swept_a_running_one_kept`: `other-dir` is old with a free lock, so only the prefix keeps it; stronger (d7)
- `tests/test_mutation_script.py::test_a_worktree_sweeps_first_and_holds_its_lock_while_it_lives`: asserts the lock's name; stronger (d8)

- `tests/test_aws_host.py::test_a_remote_run_returns_at_once_and_arms_the_stop_timer`: order replaces the time bound. The job ends only when the test releases it after the launch returned, so a launch that waits never returns (a 20 s timeout fails it). The 4 s bound still flaked under load in the third audit. Not weaker: plant t1 is still caught (plants.txt)
- `tests/test_aws_host.py::test_a_remote_run_returns_at_once_and_arms_the_stop_timer` (check removed): the `< 4` s assert is gone, replaced by the order check above (the job is released only after the launch returned; `.rc` absent until then). A waiting launch fails by the 20 s timeout instead; plant t1 caught
- `tests/test_aws_host.py::test_a_remote_run_returns_at_once_and_arms_the_stop_timer` (early exit): the `raise AssertionError` in the timeout branch is the failure itself (a launch that waited), after releasing and killing the job so nothing is left running; not a skip
- `tests/test_aws_host.py::test_one_unread_state_is_no_stop`: parametrized over a failed, an empty and a `None` reply; stronger (plants c5, c5')
- `tests/test_aws_host.py::test_a_signal_mid_run_still_ends_the_host_once`: INT pairs added; stronger (plant c4)
- `tests/test_aws_host.py::test_a_poll_that_ends_early_keeps_the_log_and_ends_the_host`: the misses case counts exactly 10 ssh checks; stronger (plant c1)
- `tests/test_aws_host.py::test_a_record_returns_its_exit_and_brings_the_gate_back_only_when_it_passed`: asserts run.sh's 600 min and the 37200 s deadline; stronger (plants c2, c3)
- `tests/test_mutation_script.py::test_a_killed_runs_worktree_is_swept_a_running_one_kept`: a free lock at 30 s is kept, and the prune fails without a crash; stronger (plants c7, c8)

- `tests/test_aws_host.py::test_a_term_mid_run_still_ends_the_host` renamed `test_a_signal_mid_run_still_ends_the_host_once` and parametrized over TERM/HUP pairs: stronger, it now counts terminate and revoke as exactly once and drives HUP (plants b3, b9, b10)
- `tests/test_aws_host.py::test_every_way_aws_record_stops_is_a_test_here` renamed `test_every_message_aws_record_says_is_a_test_here`: the old name claimed more than it reads (messages); it now reads `usage:` too and needs 13 messages, not 12
- `tests/test_mutation_script.py::test_a_killed_runs_worktree_is_swept_a_running_one_kept`: times are absolute (6 h ± a margin, not LOCKLESS_S-relative), and it adds a symlinked folder and the prune call; stronger (plants b1, b2, b2', b5)

- `tests/test_aws_host.py::test_a_remote_run_returns_at_once_and_arms_the_stop_timer` (body changed): the job runs 8 s, not 2, so a launch that waits is told from one that doesn't by 4 s, not 0.5 s; pre-push's load pushed an honest launch past 1.5 s three times this session
