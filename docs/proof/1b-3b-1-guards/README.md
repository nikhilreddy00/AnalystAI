# 1b-3b-1 guards: proof

The guards from 1b-3b-1's retro, in the order of what they cost that session.

## 1. The hook runs every test that imports a changed module (PR2-04)

Red: `test_a_push_runs_every_test_that_imports_a_changed_module`,
`test_a_changed_package_init_runs_every_test_under_the_package` and
`test_the_hook_runs_the_changed_modules_importers` failed on `importers` missing from
`scripts/push_checks.py` and from the hook. Then green: 41 passed.

Replayed on 1b-3b-1's own diff (`9dee2a4..1505506`):

- **First draft, every importer:** 53 of 133 test files, including `tests/test_read_gate.py`.
  32 came in only because a message in `agents/analysis_agent.py` changed. On the Mac, `-n 8`:
  `3054 passed, 245 skipped, 3 xfailed … in 643.50s (0:10:43)`, close to the whole suite.
- **Second draft:** a test runs only if it imports the changed module and names a top-level
  definition whose code changed (`changed_defs`, from the AST, so moved lines and comments don't
  count). Red: `test_an_importer_runs_only_when_it_names_a_changed_definition` and
  `test_the_changed_definitions_are_read_from_the_code_not_the_lines`. Then green: 44 passed.

```
agents/analysis_agent.py ['run_analysis_agent']
api/rate_limit.py ['ROUTES']
api/routes/imports.py ['MAX_REFRESHES', '_FULL', '_YOURS', '_slot', '_start', 'create_import', 'refresh_import']
memory/session_store.py ['InMemorySessionStore']
sandbox/executor.py ['E2B_ERRORS', '_unavailable', 'log', 'run_code']
19 True
```

  19 files, still including `tests/test_read_gate.py`:
  `946 passed, 50 skipped, 2 xfailed … in 329.78s (0:05:29)`.

That's about 3 minutes more than the old hook for a branch like 1b-3b-1, and nothing for a branch
that changes only docs or tests. The alternative was a red CI run (~24 min) plus another push.
Choosing the tests takes 0.3 s.

### The review round (P58-108)

Three of the four reviewers found that the second draft selected **nothing** in these cases:
- a changed statement it couldn't name: a call at import such as `app.add_middleware(...)`, a
  re-export, an `if`/`try` block, a tuple or subscript target, a name bound twice;
- a deleted module, or a renamed module's old path;
- a changed `tests/conftest.py`;
- a module named only in a string (`monkeypatch.setattr("connectors.imports.X", …)`).

Red with the new tests on f3fda6b's code (the working tree, before c83455e): `7 failed, 45 passed`.
Then green at c83455e: 108 passed with the mutation script's tests. The 1b-3b-1 replay still selects 19 files, `test_read_gate.py` among them.

The mutation harness won't plant `scripts/push_checks.py`: it leaves `tests/test_push_checks.py`
out, since that file reads the sources mutmut rewrites. So these plants ran in a plain worktree of
HEAD, each counted as caught when the tests fail with it:

```
== g1 an unnamed change selects nothing: caught ['4 failed, 49 passed in 3.23s']
== g2 deletions dropped again: caught ['1 failed, 52 passed in 3.35s']
== g3 no conftest rule: caught ['1 failed, 52 passed in 3.25s']
== g4 no dotted strings: caught ['1 failed, 52 passed in 3.18s']
== g5 any file name passed on: caught ['1 failed, 52 passed in 3.21s']
== g6 a substring match: caught ['1 failed, 52 passed in 3.20s']
== g7 the preflight bounded at 300 s: caught ['3 failed, 53 deselected in 1.70s']
== g7 (PYTEST_TIMEOUT=0 inherited): caught ['3 failed, 53 deselected in 1.68s']
```

g3 and g7 passed on the first try, and each test was fixed before the run above:
- g3's case used `test_read_gate.py`, which imports `tests.conftest` itself.
- g7's test inherited the harness's own `PYTEST_TIMEOUT`.

## 2. Every test is bounded, at 900 s (P58-107)

Red: `test_a_hung_test_fails_instead_of_hanging_the_run`, `assert '' == '300'`. Then green.

The first bound was 300 s. CI's first run on this branch had a legitimate test go past it:

```
FAILED tests/test_dashboard_filters.py::test_every_filter_partitions_and_matches_the_group_answer[saas_subscriptions] - Failed: Timeout (>300.0s) from pytest-timeout.
```

It's now 900 s, three times the slowest call measured anywhere (294 s, instrumented on AWS). That
is still a bound: CI's shards run 14–21 min.

A test that awaits an `asyncio.Event` for ever, run under the repo's config at the 300 s bound
(the plugin behaves the same at 900):

```
E           Failed: Timeout (>300.0s) from pytest-timeout.
FAILED ::test_waits_for_ever - Failed: Timeout (>300.0s) from pytest-timeout.
1 failed in 300.32s (0:05:00)
```

The mutant runs keep their own bound: pytest-timeout reads `PYTEST_TIMEOUT` before the ini value
(`get_env_settings`). The code review found that the preflight and the stats run had none, so they
would have taken pyproject's bound against AWS's 294 s instrumented call. `child_env` now sets
`PYTEST_TIMEOUT=0` unless given a bound (plant g7).

## 3. A shared limit says what a few users can do to the rest (P58-105)

A judgement call for the reviewer, so it lives in `CODING_STANDARDS.md`, not in a check.

## 4. The ledger's summary prints its own fix

With the C0 count planted one short, the test now says:

```
E       AssertionError: paste these rows into the summary table:
E         | C0 | 154 | 40 | 53 |
```

On its first real use in this branch, it printed `| D | 4 | 0 | 12 |` when PR2-04 got its check.

## 5. The Linux run's collection (P58-109)

This branch's first push stopped in the pre-push Linux run, because `pyproject.toml` is among the
files that run reads:

```
ERROR collecting tests/test_mutation_script.py
tests/test_mutation_script.py:304: in <module>
    _IN_GIT = subprocess.run(["git", "-C", str(ROOT), "ls-files", "--error-unmatch",
E   FileNotFoundError: [Errno 2] No such file or directory: 'git'
```

The same error on the Mac, with git off the PATH, in 4 s:
`test_the_linux_tests_collect_where_git_is_missing` failed, and passes with the fix.

Once the file collected, the second push's Linux run showed six of its tests had never passed
there: `6 failed, 523 passed, 119 skipped`, each a `FileNotFoundError: … 'git'`.
- The image now installs git, as CI's runners have it. Five of the six build a repo in `tmp_path`.
- The sixth reads this checkout's HEAD tree and is `needs_git`, because `/src` holds copies.

`scripts/linux_tests.sh tests/test_mutation_script.py`:
- before `needs_git`: `1 failed, 53 passed, 2 skipped` (the HEAD-tree test,
  `git -C /src rev-parse HEAD^{tree}` exit 128);
- after: `53 passed, 3 skipped`. On the Mac the test still runs (1 passed).

## Tests changed

- `pyproject.toml::tool.pytest` (pytest options): adds `timeout = 900`, a bound on every test. It changes no assertion: a test that passed still passes unless it runs for more than 15 minutes. CI's first run on this branch checked that at 300 s and found one that does (a dashboard-filter test), which is why the bound is 900.
- `tests/test_holdout.py::test_prs_lists_merged_ranges_newest_first` (check changed): its window was the last 15 merged PRs, and #54's merge pushed #39 out of it, so it failed on main as well. The window now reaches back to #39 however many PRs have merged since. Same assertion, no time bomb.
- `tests/test_push_checks.py::<module>` (module changed): six tests added, none changed.
- `tests/test_retro_ledger.py::<module>` (module changed): `UNENFORCED` goes from 76 to 75 because PR2-04 got a check. This is the ratchet going down, as its docstring says.
- `tests/test_mutation_script.py::<module>` (module changed): `_IN_GIT` is false where there is no git binary (the Linux image), so `needs_git` skips there as it does in mutmut's untracked copy. It changes nothing where git exists (the Mac, CI). P58-109.
- `tests/test_mutation_script.py::test_the_stats_hour_is_kept_and_reused_for_the_same_tree_tests_and_host` (decorator changed): `@needs_git`, the file's own marker for tests that read this checkout. It skips only where there is no checkout (the Linux image's copies, mutmut's copy), and it still runs on the Mac and in CI (1 passed). P58-109.
- `tests/test_mutation_script.py::test_every_child_has_a_key_and_the_callers_wins` (body changed): two lines added and none changed. With the inherited variable cleared, `child_env()` sets `PYTEST_TIMEOUT=0`; this is the review's preflight bound (plant g7). Stronger, not weaker.
- `tests/test_retro_ledger.py::test_summary_counts_match_the_rows` (body changed): the same `got == want` assertion, now with a message that prints the corrected rows. Not weaker.
