# Part 6c-fixes-1b-3a: proof the four prose rules are checks now (2026-12-13)

The one product file is `evals/run.py`, the eval harness (it never runs in the app), so nothing a
user sees moved and there is no `scripts/live_check` run; a paid eval would only re-show what the
tests show. The proof is each check run for real on AWS (m6a.2xlarge, CI's four databases,
`taskset -c 0-3`): red on its parent's code, red on its plants, green on the branch.

## 1. Red before the code, green after

[red.txt](red.txt): S3, S6, M2/M6's red commits fail on their parents' code (12, 4, 8); the four
reviews' findings red first (24, 1, 17); the touched files green at HEAD (141).

## 2. The checks on their plants

[plants.txt](plants.txt): 21 plants, one edit each to the code. 19 caught on the first run. Two
survived, and each survivor's test was made to fail on it (PR9-07's class, rec 1):
- (e) the hook anchored anywhere: the allow cases passed for the wrong reason (a quote right after
  `-f`). Cases with text after `-f` added; the hook now strips heredoc bodies and quoted text
  instead of anchoring, and its plants (p), (q) are caught.
- (t) prefixes accepted: `--rec` read as `--record` failed later with "--record" in its words. The
  test names argparse's refusal; rerun: see §3.

## 3. The suite, and plant (t) again

- The full suite at 09ea60f (every code commit in; later commits are tests and docs), AWS, CI's four
  databases: `5809 passed, 3 skipped, 9 xfailed in 2947.18s (0:49:07)`, exit 0.
- Plant (t) rerun at fc9d336: caught (`1 failed`); the touched files at fc9d336: `269 passed`
  ([plants.txt](plants.txt), end).

## Tests changed

- `tests/test_shell_edit_hook.py`, `tests/test_mutation_script.py`: new test functions only.
- `tests/test_plan_steps.py::test_every_branch_merged_since_the_cutoff_has_its_part_and_each_part_holds` (body changed): stricter, not weaker: outside CI the checked-out branch's Part is due too, so the pre-push hook reads it (CI went red first on this Part's form, P58-102); red on the old note, green on the fixed one
