# 1b-3d-2-mutants: every changed tooling line mutated, its kills recorded and checked

P58-136's class fix: no hand-picked line list. Each claim below has its artifact.

| # | Claim | Artifact |
|---|---|---|
| 1 | `scripts/diff_mutants.py` mutates every line the branch adds under `scripts/` and `.githooks/` (Python by AST, shell by line). Each mutant runs the file's own tests in a worktree of HEAD. | `tests/test_diff_mutants*.py`; plants d1–d16 |
| 2 | The record names the code that ran: a key is the file, the scope's sha, the mutated scope's sha and a label. An edit anywhere in the scope, a copied line or a duplicate statement is unrecorded. | plants d19, d21 |
| 3 | A mutant changes one span of HEAD's text and keeps its comments, quotes, shebang and line count. A shell mutant parses. | plants d17, d18; `tests/test_diff_mutants_golden.py` |
| 4 | A kill is a FAILED/ERROR line or a timeout. A signal, a usage error or exit 3 is ERROR, and a full disk is never a kill. | plants d20, d22, d8, d10 |
| 5 | The diff is HEAD's plumbing `diff-tree` under any user config, with a numstat tripwire. `--check` reads the committed record, and an empty or unknown base exits 2 in both scripts. | plants d24, d25, d26 |
| 6 | The record: `diff_mutants.py $(git merge-base HEAD origin/main) --check` exits 0 with "894 mutants, each killed or named", re-earned from empty in five batches (469/500, 449/500, 242/244, 27/28, 1/1). | `docs/mutation/diff_kills.json`, `diff_equivalents.json` (4 named, each with its reason) |
| 7 | CI's zero-suites and the pre-push hook run `--check`. A red one stops the push. The ruleset "main: CI must pass" makes CI required. | `tests/test_pre_push_runs.py::test_a_red_mutant_check_stops_the_push` |
| 8 | The wall clock (D1-59): one `BASE`; a branch cut before its fork's merge keeps its first hours. `ledger.py`'s mutmut record is clean (`mutation.py --check origin/main` exit 0). | plants d27–d29 |
| 9 | P58-81: the push runs the git readers in mutmut's copy too, as a record's preflight does (~50 s). | plant d30; [detached.txt](detached.txt) |
| all | 30 of 30 plants caught at 02deeeee | [plants.txt](plants.txt) |

## Tests changed

- `tests/test_live_check_up.py::test_up_refuses_a_linked_worktree_before_it_touches_a_port` (body changed): adds a case where the main checkout's `.git` is a symlink. It must still pass as the main checkout. A diff_mutants survivor (`pwd -P` dropped) showed nothing tested that case. The existing asserts are unchanged.
- `tests/test_mutation_script.py::test_the_preflight_runs_in_the_tree_mutmuts_stats_run_in` (check changed): `preflight` takes `wt` as a third argument (its temp files go beside the worktree, P58-67 rec 4). The check still refuses a preflight run in `wt` (`preflight(tests, wt` is absent) and asks for the tree.
- `tests/test_mutation_script.py::test_the_stats_hour_is_kept_and_reused_for_the_same_tree_tests_and_host` (check changed): the same call's new text, `preflight(tests, tree, wt)`, in the same order check.
- `tests/test_pre_push_runs.py::test_the_hook_runs_its_checks_in_order_and_the_long_call_holds_every_pick` (body changed): adds the hook's new `diff_mutants.py <base> --check` call to the order. It also checks that each base-diffing pick ends in the base. Nothing is removed.
- `tests/test_push_checks.py::test_the_readers_command_reads_gits_paths_and_prints_test_files` (body changed): the fake `subprocess.run` now records its argv, so the test pins git's exact command. It adds a refused `-p` and checks that the next command is still its own. These are diff_mutants survivors. Nothing is removed.
- `tests/test_plan_steps.py::test_every_branch_merged_since_the_cutoff_has_its_part_and_each_part_holds` (body changed): `part_commits(branch, BASE)`. The base has no default any more (D1-59: its default lived in three copies), so the call names the one `BASE`, which is origin/main. Its files and checks are unchanged.
- `tests/test_plan_steps.py::test_every_branch_merged_since_the_cutoff_has_its_part_and_each_part_holds` (check changed): the same call. The assert reads its result as before.
- `tests/test_wall_clock.py::test_a_branchs_work_is_read_from_git_merged_or_checked_out` (body changed): each temp-repo call now passes `"main"`, that repo's own base. Before, that was the default; there is no default now. The expected values are unchanged.
- `tests/test_wall_clock.py::test_a_branchs_work_is_read_from_git_merged_or_checked_out` (check changed): the same calls inside its asserts. The values asserted are unchanged.
- `tests/test_wall_clock.py::test_a_detached_checkout_stays_its_branchs_after_the_branch_moves_on` (body changed): `"main"` passed explicitly, for the same reason. The values are unchanged.
- `tests/test_wall_clock.py::test_a_detached_checkout_stays_its_branchs_after_the_branch_moves_on` (check changed): the same.
- `tests/test_wall_clock.py::test_an_unmerged_branch_is_found_from_a_detached_checkout_of_its_tip` (body changed): `"main"` passed explicitly. The values are unchanged.
- `tests/test_wall_clock.py::test_an_unmerged_branch_is_found_from_a_detached_checkout_of_its_tip` (check changed): the same.
- `tests/test_wall_clock.py::test_ci_finds_its_prs_branch_in_the_detached_merge_it_checks_out` (body changed): `"main"` passed explicitly. The CI path never reads the base (it reads `HEAD^1`/`HEAD^2`). The values are unchanged.
- `tests/test_wall_clock.py::test_ci_finds_its_prs_branch_in_the_detached_merge_it_checks_out` (check changed): the same.
- `tests/test_wall_clock.py::test_every_parts_wall_clock_is_the_tools_line_and_true` (check changed): the guard recomputes the start as the tool does, with `BASE`, from `got["reach"]`, through `session_start(..., floor, reach)`. With local `main` stale it had read a different base than the tool. All 23 earlier Parts' starts are unchanged (measured).
- `tests/test_diff_mutants_run.py::test_a_script_test_alone_is_the_own_test_and_the_hooks_are_in_scope` (check removed): its repo-reading assert moved unchanged to `test_the_generators_own_tests_run_on_each_of_its_mutants`. That test skips where ROOT is no checkout's top: in mutmut's copy, git reads a pathspec from the copy's folder and found no files, so the assert was red there only (P58-81, [detached.txt](detached.txt)).
- `tests/test_diff_mutants_run.py::test_the_hooks_detached_readers_run_exactly_in_their_worktree` (body changed): `runnable` is stubbed to give no tests, so the test still pins the first, detached run alone. `detached()` now runs the git readers a second time in mutmut's copy, and that run is pinned in `tests/test_push_checks.py::test_the_git_readers_run_again_as_a_records_preflight_runs_them`.
- `tests/test_suite_script.py::test_a_red_suite_names_a_test_database_killed_beside_it` (body changed): the fake worktree is a fresh folder per call, and the fake `Popen` records its argv, so the test pins the suite's exact pytest command (the defaults, or the given options in their place). These are diff_mutants survivors. The OOM check is unchanged.
