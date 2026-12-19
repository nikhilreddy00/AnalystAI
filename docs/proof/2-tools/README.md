# Part 2-tools: proof (2026-12-19, branch `5.8c-2-tools`)

The gates' hand lists are derived from their source of truth, and the reader's CPU is measured on
CI.

| item | claim | proof |
|---|---|---|
| 1 | `caller_tests` picks only tests whose imports reach the defining module, and never drops a real caller | [callers.txt](callers.txt) |
| 2 | the reader child's CPU for the cell-bound workbook, measured on CI | [read_cpu.txt](read_cpu.txt) |
| 3 | mutmut's copy is every tracked file (`also_copy` deleted) | [red.txt](red.txt) |
| 4a | `SOURCE_GUARDS` derived from what each test runs | [guards.txt](guards.txt) |
| 4b | readers found by AST | [red.txt](red.txt) |
| 5 | bounds named by a measurement file, at 2× headroom | [red.txt](red.txt) |
| 6 | an A/B number printed only beside its A/A control | [red.txt](red.txt) |

## Tests changed

- `tests/test_mutation_script.py::test_every_test_that_lists_the_repos_files_through_git_is_a_source_guard` (deleted): renamed and widened to `test_every_test_that_lists_greps_or_clones_the_repo_is_a_source_guard`. Its rule was `ls-files` only. The copy measurement (guards.txt) shows `git grep` and `git clone` fail or pass vacuously there the same way, so the rule now covers all three verbs, each pinned by a file that uses it. It also refuses a stale entry. Nothing it checked before is dropped.

- `tests/test_one_definition.py::test_a_spells_ended_statuses_are_read_once` (body changed): finds who reads `.ended` with `scripts/references.readers` (AST, every product file). It used a line regex over the hand list `SHARED` (agents, guardrails.py, domain_pack). The check is wider: it now also reads api/, connectors/, orchestrator/, evals/ and the rest. Its one new exception is `evals/reference_kpis.py`, the oracle, which is built apart from the product by design. The allowed reader is still only `domain_pack/spell.py::_ended_undated`, now named by function instead of by line range.
- `tests/test_one_definition.py::test_shared_code_never_names_a_pack_role` (body changed): the same AST scan, reading only from `roles` (`roles[...]`, `ctx.roles[...]`, `roles.get(...)`, `... in roles`), so a read split across lines is found too. The scan is wider than `SHARED`. Its exceptions are `evals/cleangen.py` and `evals/run.py`, the dataset generators, which name the roles of the datasets they build. Neither is shared code, and the old regex never read them.

- `tests/test_mutation_script.py::test_every_repo_file_a_test_names_is_in_mutmuts_copy` (deleted): it checked the hand list `also_copy` against the `ROOT / "..."` paths a test names, by text. That list is deleted (item 3). The copy is now every tracked top-level entry, and `test_mutmuts_copy_is_every_tracked_file` replaces this test. The new test checks that a tracked file under a folder is copied, that an untracked one is not, that the preflight passes in the copy, and that pyproject keeps no hand list. The paths the old test missed (f-strings, a third part, subfolders) can no longer be missed: every tracked file is copied.
- `tests/test_push_checks.py::<module>` (module changed): `TREE_GUARDS` names the replacement test, matching the pre-push hook's always-run list.

- `tests/test_mutation_script.py::<module>` (module changed): adds `_CALLERS` and `_MUST_PICK`, the temp repo for the new caller test (one file per way a test reaches a function).
- `tests/test_mutation_script.py::test_a_narrow_run_refuses_the_oracle_and_the_properties` (body changed): its fake `record_tests` now takes `**k`, because `main` passes `ref=args.lines` (the diff that says which file each name is from). Its assertions are unchanged.
- `tests/test_mutation_script.py::test_a_record_naming_part_of_the_refused_functions_stops_in_main` (body changed): the same `**k` on its fake `record_tests`. Its assertions are unchanged.

- `tests/test_big_uploads.py::test_a_workbook_at_its_cell_bound_reads_inside_the_readers_limits` (body changed): the same change, described below.
- `tests/test_big_uploads.py::test_a_workbook_at_its_cell_bound_reads_inside_the_readers_limits` (early exit): the reader child's CPU and wall limits are raised ×10, but only inside this test, so that a read slower than the product's bound still finishes and returns its CPU figure. Before, the 12-19 nightly's refusal left no number. A spy on `csv_connector._outcome`, the module global the read calls, records the payload's `cpu_s`. The test warns that figure, and it now asserts `cpu <= 30`, the product's own bound. Before, the refusal itself failed the test. The CPU claim is unchanged: the read fits inside the reader's 30 s. Weakened: the 120 s wall limit is no longer exercised here (raised to 1200 s so a slow read finishes); nothing else bounds this read's wall time in a test, and the CI call took 28.76 s (read_cpu.txt). No plant covers this change: it is a measurement, and its red is the 12-19 nightly's refusal (red.txt).
