# 1b-3b-2-3 retro: proof (2026-12-15, branch `5.8c-1b-3b-2-3-retro`, the Mac, $0, no AWS)

The six findings of 1b-3b-2-3a's retro, in the order they cost that session (12.1 h against a 7 h
estimate; nearly all of it the mutation record). Each test went red at its own commit, then green;
9 plants, 9 caught, one only after its test was fixed: [plants.txt](plants.txt).

## 1. A record that names part of what the gate refuses is refused (P58-67)

Red (33d5457): `ImportError: cannot import name 'record_split'`. Green: 57 passed.
A `--record` naming only some of the functions `--check` refuses now stops with the one command
naming them all, so mutmut's serial stats phase (~3.4 h on AWS for `imports.py`'s ~115 caller
test files; the mutants took 2 min) runs once, not once per stage.

## 2. The tests that read git run in a detached worktree before a push (P58-81)

Red (dfccc1e): `ImportError: cannot import name 'git_readers'`. Green: 55 passed.
The hook's new step, `push_checks.py detached`, runs the 15 test files that read git in a
`--detach` worktree of HEAD, the tree a mutation record's preflight and `suite.py` use:

```
at c557325 (strike 2's code), test_wall_clock.py in a detached worktree:
E               AssertionError: ## Part 6c-fixes-1b-3b-2-3a (...): no commits of 5.8c-1b-3b-2-3
1 failed, 9 passed in 5.16s
at HEAD, uv run python scripts/push_checks.py detached:
702 passed, 2 skipped, 6 warnings in 58.74s        (took 60s)
```

Strike 2 would have been red here, on the Mac, in a minute, before the AWS launch.

## 3. The stats phase says its length and its progress (P58-67)

Red (ab61482): `ImportError: cannot import name 'stats_estimate'`. Two small live runs on the Mac:

```
stats phase: 1 test files, serially: no stats phase measured on this host yet; progress: tail .live/stats-progress.log
.live/stats/durations.jsonl: {"host": "darwin-10cpu", "files": 1, "s": 126}
stats phase: 1 test files, serially: ~0.0 h (1 test files took 0.0 h on this host last time); ...
```

Those runs predate cd3ba74, which says minutes under an hour ("~1 min (2 test files took 1 min
…)"); that form is checked by the unit test only.

## 4. run.sh finds uv over a bare ssh; a missing command keeps the timer (P58-103)

Red (a540938): `assert ('127' == '0'` (command not found). Green: 10 passed.
Not built: a time limit read from the job. Item 3's estimate prints at the start of every
record, and the limit is sized from it.

## 5. `--plant` prints its E line; a flag is never a test (P58-108)

Red: `ImportError: cannot import name 'failure_line'`. Live:

```
$ uv run python scripts/mutation.py --plant scripts/ledger.py '<P14>' --tests tests/test_wall_clock.py -k detached_checkout_of_its_tip
E       assert (None)
FAILED tests/test_wall_clock.py::test_an_unmerged_branch_is_found_from_a_detached_checkout_of_its_tip
plant in scripts/ledger.py: caught
```

## 6. hours.sh prices by instance type; `scripts/aws_ip.sh` (P58-103)

Red (3dc5d0b): `2.00 h over 2 boots, ~$0.70 at $0.35/h`; (a3e1a80) `aws_ip.sh: No such file`.
Live, from the office with the group allowing the home IP (nothing changed, exit 1):

```
ssh allows 108.48.175.208/32; this machine is 73.134.128.179. To swap (confirm first):
  aws ec2 authorize-security-group-ingress --region us-east-2 --group-id sg-0b4c712d356101dcf --protocol tcp --port 22 --cidr 73.134.128.179/32
  aws ec2 revoke-security-group-ingress --region us-east-2 --group-id sg-0b4c712d356101dcf --protocol tcp --port 22 --cidr 108.48.175.208/32
```

The prices are list prices kept in the script (m6a.xlarge $0.1728/h, m6a.2xlarge $0.3456/h,
m7i.2xlarge $0.4032/h), unchecked against AWS's pricing API; another type prints hours only.

## Review round

Four reviewers (the Part note's Audit line). The important one: the code review ran the new
check and it was red on this branch, as meant:

```
$ uv run python scripts/push_checks.py detached        (before 6b70a80, the plant fix)
FileNotFoundError: .../analystai-mutation-*/mut/.venv/bin/python      1 failed, 703 passed
$ uv run python scripts/push_checks.py detached        (after)
707 passed, 2 skipped, 6 warnings in 60.95s (0:01:00)   exit 0, 62 s
```

The rest, each red first (a1a0e91, b02c4c1, 6b98829): `aws_ip.sh` validates checkip's reply and
reads any port-22 rule holding the IP (a /16, a port range, all protocols) and a missing group;
`run.sh` checks the command behind `env`/`nice`/`taskset`; `hours.sh` says an unreadable type;
git readers are found however git is quoted and listed in HEAD's worktree, and none is refused;
the stats timing is a tested helper, its history skips a cut line, each run has its own log;
`record_split`'s call in `main()` has a test (it passed: coverage, not a bug).

## Tests changed

- `tests/test_aws_host.py::_stubs` (body changed): `mkdir(parents=True)`, so one test can stub per case.
- `tests/test_aws_host.py::test_the_host_reports_its_hours_from_its_boots` (body changed): its flat
  `$0.35/h` line became one per instance type, plus an unreadable one (the behaviour it pinned is
  the one fixed).
- `tests/test_aws_host.py::test_the_host_reports_its_hours_from_its_boots` (check removed): the
  `~$0.70 at $0.35/h` check, replaced by the per-type prices; the 2.00 h over 2 boots stays checked.
- `tests/test_aws_host.py::test_the_ssh_check_says_whether_this_machines_ip_is_allowed_and_how_to_swap_it`:
  its `aws` stub answers `IpPermissions` as JSON (the script now reads whole rules), same cases.
- `tests/test_mutation_script.py::test_every_child_has_a_key_and_the_callers_wins` (body changed):
  a check added, never weakened: no child gets CI's shard or order (P58-85).
- `tests/test_mutation_script.py::test_a_narrow_run_refuses_the_oracle_and_the_properties` (body changed): it stubs `check` to refuse nothing; its `--record` case met `record_split`'s
  `check("main")`, which CI's checkout of the PR reads as every function refused. The narrow
  refusal it pins is unchanged.
- `tests/test_mutation_script.py::test_a_plant_says_its_failure_line_and_a_flag_is_never_a_test`:
  its CLI call went from `f --tests=-rf tests/test_x.py` to `f --tests=-rf` (argparse refused the
  trailing path before the check ran; the real case is `-rf` alone as the tests).
