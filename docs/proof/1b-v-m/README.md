# Part 6c-fixes-1b-v-m: the evidence gate under its own mutation gate (2026-12-09)

`scripts/evidence.py` (the gate that refuses a weakened test) left 235 of 1,182 mutants alive on
main: 235 changes to its rules no test noticed. This branch changes no product code (scripts/,
tests/, docs/), so the proof is the gate's own numbers, run for real, not a screenshot: no
`scripts/live_check` run, nothing a user sees changed.

## 1. Every function at 1.0 or its survivors named

[scores.txt](scores.txt): before (main, 17c6304) 947 killed, 235 left; after (4cfd1fc) 1,116
killed, 15 left, all 15 named equivalents in `docs/mutation/gate.json` with their reasons
(`mutation: exit 0`). 29 of 41 functions at 1.0; the other 11 hold only named equivalents.

The record (m2, 2026-12-12, at fbf3fee on AWS m6a.2xlarge, 4 CPUs: the Mac ran out of memory on it),
over all 109 runnable caller test files:

```
1131 mutants on lines changed since 0688f715c528a25ebba731baf96b37ad9ae7ff70^
each test bounded at 780 s (10× the slowest call mutmut measured)
killed by the time or memory bound (2; check each is a hang or a runaway, not a slow equivalent): scripts.evidence.x_changes__mutmut_40 scripts.evidence.x_changes__mutmut_48
survivors on lines changed since 0688f715c528a25ebba731baf96b37ad9ae7ff70^: 15, 15 of them named equivalents in docs/mutation/gate.json
mutation: exit 0
```

Mutants 40 and 48 of `changes` grow a list forever (the m1 run named 48 a hang). `--check main` at
d730142 (gate.json committed): `mutation: exit 0`.

## 2. Each new test red first

[red.txt](red.txt): the five gaps the survivors exposed (F1–F5), the status allow list and the
review's two fixes, each red on main's code; one survivor per family planted against the new test
alone, "caught" (two MISSED as planned until their fix landed, shown).

## 3. A blind holdout: 9/10, then 10/10

[plants.txt](plants.txt): 10 bugs by an agent that read only evidence.py. Run 1 missed one: "xfail"
dropped from a module constant, the mutation gate's documented blind spot. Every member of the
gate's constant sets is now pinned; run 2: 10/10.

## 4. No verdict a real PR got changed

[replay.txt](replay.txt): the last 20 merged PRs give the same problems, line for line, before and
after the fixes and deletions.

## Tests changed

- `tests/test_evidence.py::<module>` (module changed): new module-level constants only (VALUES, MODULE, MODULE_CHANGED, PYTEST_OPTS, NO_ROW), the bases of this branch's new tests; no statement that was already there changed
- `tests/conftest.py::<module>` (module skip): no test is skipped; the new `pytest_sessionstart` hook (m2) acts only on Linux (`sys.platform == "linux"`: macOS doesn't enforce RLIMIT_DATA), under a mutmut mutant, and is inert everywhere else
- `tests/conftest.py::pytest_runtest_logreport` (body changed): it names a mutant the new memory bound killed (`MemoryError`) beside the hang bound's (`Timeout (>`); the timeout case is unchanged, so this widens what it reports
- `tests/test_mutation_script.py::test_a_mutant_that_loops_forever_fails_its_test_never_a_timeout_and_never_a_fake_kill` (check changed): `COLD_START_S` 30 → 60 (AWS runs the tests ~3.5× slower), so the refusal's edge moved from 196 s to 391 s; it still checks both ends, the slowest that fits (390 s) and the first refused (391 s), and adds AWS's real 294 s
- `tests/test_mutation_script.py::test_a_mutant_that_loops_forever_fails_its_test_never_a_timeout_and_never_a_fake_kill` (expected value changed): the same change: the cap is (0 + 60) × 15 − 2 × 60 = 780, not 390
- `tests/test_push_checks.py::test_the_linux_run_reads_every_test_of_linux_only_behaviour` (expected value changed): one more file in the list, `tests/test_mutation_script.py`, whose new RLIMIT_DATA test is Linux-only; the push's colima run now reads it too, so the check is wider, not weaker
- `tests/test_mutation_script.py::test_the_bound_times_the_call_mutmut_measured_and_mutmuts_limit_covers_a_cold_start` (expected value changed): the worktree config's `timeout_constant` follows `COLD_START_S`, now 60
