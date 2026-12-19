# Part 6c-fixes-1b-3c retro: proof (2026-12-19, branch `5.8c-1b-3c-retro`)

The 1b-3c retro's environment fixes.

- **Two tests red under the plant runner's environment** ([red.txt](red.txt)):
  - **What failed:** `mutation.py --plants` runs every test under `child_env()`, which sets
    `PYTEST_TIMEOUT`. `tests/conftest.py::_bound_property_tests` returns early when that variable
    is set, so the two tests that call it failed there, on main too. That is why 1b-3c's second
    holdout scored 0/6 ERROR on its baseline.
  - **The fix:** each test now unsets the variable, as their sibling test already did.
  - **The proof:** run under `child_env()`'s variables, the tests fail on main and pass on the
    branch. The whole file passes in both environments.
- **The gate's check after every commit** ([hook.txt](hook.txt)): `.githooks/post-commit` runs
  the pre-push `mutation.py --check` (0.5 s) and only warns. Shown in a scratch worktree:
  - a commit that changes `scripts/ledger.py::part_commits` names the function and its record
    command;
  - a later commit on the same branch still warns, because the gate is checked branch-wide;
  - this branch's own commits print nothing;
  - a repo with no `origin/main` says the check was skipped. Before the silent-failure review,
    that case printed nothing at all.

  Git ignores a post-commit hook's exit status, so a silenced hook would go unnoticed.
  `test_the_post_commit_hook_shows_the_gates_problems` pins the hook's redirect: it fails when
  the hook throws its warnings away (see red.txt).

## Tests changed

- `tests/test_push_checks.py::test_the_nightlys_own_path_bare_given_under_deep_is_bounded` (body changed): the test now unsets `PYTEST_TIMEOUT` with `monkeypatch` before it calls `_bound_property_tests`, which returns early when that variable is set. `mutation.py`'s `child_env()` sets it, so the test was red in every plant run. Its assertion is unchanged.
- `tests/test_push_checks.py::test_the_bound_says_when_it_cant_read_a_tests_examples_and_skips_without_the_plugin` (body changed): the same unset of `PYTEST_TIMEOUT`, for the same reason. Its assertions are unchanged.
