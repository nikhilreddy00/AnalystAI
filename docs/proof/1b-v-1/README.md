# Part 6c-fixes-1b-v-1: proof that a weakened test can't reach main unexplained (2026-12-09)

This part changes no product code (scripts/, tests/, docs/, the hook, ci.yml), so the proof is the
gate itself run for real: `git push` through the pre-push hook to a local bare remote in the
scratchpad (GitHub never saw a plant), and CI's exact command on plants (the canary test, which
runs in CI's own suite). No `scripts/live_check` run: nothing a user sees changed.

## 1. Before: main lets a deleted assert through every check

[before_push.txt](before_push.txt): main's hook on a branch that deletes
`assert g.ungrounded_numbers("Revenue doubled to 9,999.", evidence) == ["9,999"]`: ruff, pip-audit,
gitleaks, the mutation gate and 365 tests all pass (6 min).

## 2. After: the same push is refused in 0.4 s, and three more by their kind

[after_push.txt](after_push.txt): a deleted assert → `check removed`; a new `pytest.skip` →
`early exit`; `check_dtype=False` → `body changed`; product code with no proof → `no proof`. Each
prints the line to paste. With the reason line added, the step passes and the reason is on the
record for the reviewer.

## 3. A blind holdout: 12/12

[holdout.txt](holdout.txt): 12 patches on real test files by an agent that never saw the code
(StrongDM's holdout scenarios), run through ci.yml's exact command: 9 weakenings red, each by its
kind (incl. a widened `approx` tolerance, a dropped parametrize case, a return buried in an `if`, an
assert dropped from a helper, a rename with an assert dropped), 3 free changes green. Unchanged at
each of the four commits.

## 4. History it wasn't written from

[history.txt](history.txt): PR #39's `len(orders) == 12 → 16` is "expected value changed"; PR #46's
branch had product code without proof and 13 changed tests. The cost on the last 11 PRs: ~11 reason
lines a PR (one line covers a file and a kind), ≤ 0.8 s.

## Tests changed

None: this branch adds `tests/test_evidence.py` and one assert to
`tests/test_push_checks.py::test_every_ci_check_runs_in_the_hook_or_says_why` (a new check is free).
`uv run python scripts/push_checks.py evidence HEAD` exits 0 on it.
