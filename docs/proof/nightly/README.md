# The nightly fix (branch `5.8c-nightly`)

main's nightly of 2026-12-15 (run 49457230274) failed in three shards, and the two before it
were cancelled. Three causes:

1. **19 deep property tests hit the 900 s per-test bound** (P58-107, 2nd recurrence). That bound
   was 3× the slowest call at the `ci` profile's 25 examples; the nightly's `deep` draws 500. Now
   a Hypothesis test drawing more than 25 gets 900 s per 25 of its own examples, capped at
   `PROPERTY_CAP_S` (`tests/conftest.py`). The backend job's `timeout-minutes` is set above the
   longest nightly shard plus the cap, so a hang fails with its stack. A bound given by hand
   (`--timeout`, `PYTEST_TIMEOUT`) wins.
2. **The aws_host stop test signalled before `run.sh`'s traps existed**, so on a loaded runner
   bash died on the default action and wrote no `.rc`. The test now signals once the job's own
   command runs. A `bash` shim delays the job's start in the test, so a regression fails on any
   machine.
3. **A merge cancelled the running nightly** (12-12, 12-13: one concurrency group per ref). A
   nightly now has its own group and is never cancelled. A `nightly` dispatch input runs it on
   any branch before merge (P58-21's class).

Proof:
- [red.txt](red.txt): each new test red at its test commit, then green; the hook's markers on
  the real suite.
- [plants.txt](plants.txt): every plant caught.
- [nightly.txt](nightly.txt): the nightly on this branch on CI's runners; the deep tests'
  durations, which size the cap (9,300 s) and the nightly job's limit (288 min). It also found
  a fourth cause, only on a branch dispatch: no local `main`, so two git-reading tests failed.
  The backend job now makes one.

## Tests changed
- `tests/conftest.py::<module>` (module changed): adds `PROPERTY_CAP_S`, `_property_bound` and `_bound_property_tests`. A property test drawing more than 25 examples gets a scaled, capped bound, which fixes the nightly's 19 timeouts. No fixture or existing helper changes.
- `tests/conftest.py::pytest_collection_modifyitems` (body changed): one line added, calling `_bound_property_tests` before the existing perf, shuffle and shard steps. Those steps are unchanged.
- `tests/test_aws_host.py::test_a_stopped_run_records_a_failure_and_a_second_run_waits` (body changed): stronger, not weaker. A `bash` shim makes the job's slow start certain (red 3 of 3 with the nightly's error), and the test asserts the shim ran. The signal waits until the job's own command runs (`^sleep 30$`, after the traps). The first pgrep asserts exactly one job, with a message instead of raising `IndexError`. The assertions on `.rc` are unchanged.
- `tests/test_push_checks.py::<module>` (module changed): additions only, the five new tests and `NIGHTLY_SHARD_MIN` (103, from the dispatch run). No existing test or helper changes.

One bound gets looser: `tests/test_big_uploads.py:131` draws 300 examples under every profile (its own `@settings`), so its PR CI bound goes from 900 s to the cap. That is the same rule as the deep tests: it does draw 12× `ci`'s count.
