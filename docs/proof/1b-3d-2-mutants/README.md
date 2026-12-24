# 1b-3d-2-mutants: every changed tooling line mutated, its kills recorded and checked

P58-136's class fix: no hand-picked line list. Each claim below has its artifact.

| # | Claim | Artifact |
|---|---|---|
| 1 | `scripts/diff_mutants.py` mutates every line the branch adds under `scripts/` and `.githooks/` (Python by AST, shell by line). Each mutant runs the file's own tests in a worktree of HEAD. | `tests/test_diff_mutants*.py`; plants d1–d16 |
| 2 | The record names the code that ran: a key is the file, the scope's sha, the mutated scope's sha and a label. An edit anywhere in the scope, a copied line or a duplicate statement is unrecorded. | plants d19, d21 |
| 3 | A mutant changes one span of HEAD's text and keeps its comments, quotes, shebang and line count. A shell mutant parses. | plants d17, d18; `tests/test_diff_mutants_golden.py` |
| 4 | A kill is a FAILED/ERROR line or a timeout. A signal, a usage error or exit 3 is ERROR, and a full disk is never a kill. | plants d20, d22, d8, d10 |
| 5 | The diff is HEAD's plumbing `diff-tree` under any user config, with a numstat tripwire. `--check` reads the committed record, and an empty or unknown base exits 2 in both scripts. | plants d24, d25, d26 |
| 6 | The record: `diff_mutants.py $(git merge-base HEAD origin/main) --check` exits 0 with "880 mutants, each killed or named", re-earned from empty in three batches (469/500, 449/500, 242/244). | `docs/mutation/diff_kills.json`, `diff_equivalents.json` (4 named, each with its reason) |
| 7 | CI's zero-suites and the pre-push hook run `--check`. A red one stops the push. The ruleset "main: CI must pass" makes CI required. | `tests/test_pre_push_runs.py::test_a_red_mutant_check_stops_the_push` |
| all | 26 of 26 plants caught at 619f0df1 | [plants.txt](plants.txt) |

## Tests changed

- `tests/test_live_check_up.py::test_up_refuses_a_linked_worktree_before_it_touches_a_port` (body changed): adds a case where the main checkout's `.git` is a symlink. It must still pass as the main checkout. A diff_mutants survivor (`pwd -P` dropped) showed nothing tested that case. The existing asserts are unchanged.
- `tests/test_mutation_script.py::test_the_preflight_runs_in_the_tree_mutmuts_stats_run_in` (check changed): `preflight` takes `wt` as a third argument (its temp files go beside the worktree, P58-67 rec 4). The check still refuses a preflight run in `wt` (`preflight(tests, wt` is absent) and asks for the tree.
- `tests/test_mutation_script.py::test_the_stats_hour_is_kept_and_reused_for_the_same_tree_tests_and_host` (check changed): the same call's new text, `preflight(tests, tree, wt)`, in the same order check.
- `tests/test_pre_push_runs.py::test_the_hook_runs_its_checks_in_order_and_the_long_call_holds_every_pick` (body changed): adds the hook's new `diff_mutants.py <base> --check` call to the order. It also checks that each base-diffing pick ends in the base. Nothing is removed.
- `tests/test_push_checks.py::test_the_readers_command_reads_gits_paths_and_prints_test_files` (body changed): the fake `subprocess.run` now records its argv, so the test pins git's exact command. It adds a refused `-p` and checks that the next command is still its own. These are diff_mutants survivors. Nothing is removed.
- `tests/test_suite_script.py::test_a_red_suite_names_a_test_database_killed_beside_it` (body changed): the fake worktree is a fresh folder per call, and the fake `Popen` records its argv, so the test pins the suite's exact pytest command (the defaults, or the given options in their place). These are diff_mutants survivors. The OOM check is unchanged.
