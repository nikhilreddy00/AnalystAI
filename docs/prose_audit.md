# Prose audit: each standing rule, sorted

Part 6c-fixes-1b-v-2 (2026-12-12), the model Lauren Tan's text-debt audit ("All Code Is Slop (Except
Mine)", AI Engineer 2026-11-14): every mistake becomes a check, never a prompt; prose comes last. Each
bullet of the three sections below is one row:

- **delete**: no longer a rule (obsolete or trivia); removed from its source in the same commit.
- **check**: a check already holds it; the cell names the checks (`path::test`; checked to exist), then
  ` — ` and what, if anything, stays prose.
- **make a check**: should be a check; carried as an item in the handoff's next part (1b-3).
- **keep**: conduct no check can see (what to ask, when to stop); it stays prose.

`tests/test_prose_audit.py` keeps this table whole: a new bullet in an audited section fails until it
has a row here, keyed by its first 8 words (markup out; rewrapping changes nothing).

Sources: `docs/handoff/phase5_8c.md` → "Standing rules" and "Mutation gate: lessons"; `CLAUDE.md` →
"Working rules".

| id | source | opening words | verdict | check / note |
|---|---|---|---|---|
| S1 | handoff: Standing rules | Never commit keys, tokens or connection strings; keys | check | `tests/test_push_checks.py::test_the_hooks_secret_scan_never_scans_nothing_and_runs_cis_version`; `.gitleaks.toml` — gitleaks at the push (CI's pin) and in CI; "never pasted in chat" stays conduct |
| S2 | handoff: Standing rules | Repo files change only through Edit/Write (hook scripts/hooks/no_shell_edits.sh). | check | `tests/test_shell_edit_hook.py::test_the_hook_refuses_a_write_into_a_repo_file_and_nothing_else` |
| S3 | handoff: Standing rules | No pkill -f. Stop stacks with scripts/live_check, databases | check | `tests/test_shell_edit_hook.py::test_a_pkill_by_full_command_line_is_refused` — 1b-3a: `scripts/hooks/no_pkill_f.sh`; `bash -c "pkill -f x"` is not seen |
| S4 | handoff: Standing rules | Run tests as their own step, then commit | check | `tests/test_shell_edit_hook.py::test_a_piped_test_run_never_commits` |
| S5 | handoff: Standing rules | Never push with --no-verify. CI green (gh run | check | `tests/test_evidence_history.py::test_the_ci_command_refuses_each_plant_by_its_kind`; `tests/test_mutation_script.py::test_the_gate_that_guards_tests_is_itself_gated` — CI reruns what `--no-verify` skips; "the user approves every merge" stays conduct |
| S6 | handoff: Standing rules | Eval cap $2.50 per part that pays: ask | check | `tests/test_eval_budget.py::test_runs_in_flight_never_spend_past_the_cap`; `tests/test_eval_budget.py::test_the_judge_never_spends_past_its_cap` — 1b-3a: a run reserves its price before it starts; a run costing more than its price passes the cap by that excess; "ask at $2.20" stays conduct |
| S7 | handoff: Standing rules | PRs through mattpocock-skills:pr; the body ends with "🤖 | keep | how a PR is written; the body's footer is the skill's |
| S8 | handoff: Standing rules | Proof before trust (user, 2026-12-09): green tests are | check | `tests/test_evidence.py::test_product_code_needs_proof_that_links_a_file_and_is_newer_than_the_code` — the proof file is checked; what it shows (a screenshot, a live 503) is read by the user |
| S9 | handoff: Standing rules | Evidence is checked (1b-v-1): the pre-push hook and | check | `tests/test_evidence.py::test_every_branch_adds_a_follows_row`; `tests/test_evidence_history.py::test_the_hook_runs_evidence_after_the_head_checks` |
| M1 | handoff: Mutation gate lessons | Never wrap a run in caffeinate (P58-58, recurred | check | `tests/test_suite_script.py::test_a_long_run_holds_the_mac_awake_beside_it_never_around_it`; `tests/test_suite_script.py::test_a_run_whose_openssl_path_a_sip_binary_dropped_says_so_before_any_test` |
| M2 | handoff: Mutation gate lessons | Set LIVE_MAX_MINUTES (the script's default is 120) and | check | `tests/test_mutation_script.py::test_every_child_has_a_key_and_the_callers_wins`; `tests/test_mutation_script.py::test_a_record_sets_its_own_budget` — 1b-3a: a --record asks 600 min, LIVE_MAX_MINUTES still overrides |
| M3 | handoff: Mutation gate lessons | Nothing that runs containers or memory probes beside | check | `tests/test_mutation_script.py::test_a_test_database_the_kernel_killed_during_a_run_is_named`; `tests/test_suite_script.py::test_a_red_suite_names_a_test_database_killed_beside_it` — a kill is named; not running probes beside a run stays conduct |
| M4 | handoff: Mutation gate lessons | Take the function list from uv run python | check | `tests/test_mutation_script.py::test_the_gates_rerun_command_names_only_the_functions_it_refused`; `tests/test_mutation_script.py::test_a_record_runs_every_callers_tests_never_a_hand_picked_few` |
| M5 | handoff: Mutation gate lessons | zsh doesn't split $VAR into words: write ${=A} | delete | shell trivia, not a rule; M4 says to paste the printed line |
| M6 | handoff: Mutation gate lessons | Narrow runs (--tests, no --record) find survivors fast. | check | `tests/test_mutation_script.py::test_a_narrow_run_refuses_the_oracle_and_the_properties` — 1b-3a: `NARROW_SLOW`; --record and --plant keep them |
| M7 | handoff: Mutation gate lessons | Only survivors can be named in gate.json ({old, | check | `tests/test_mutation_script.py::test_a_survivor_is_unexplained_unless_named_as_often_as_it_is_left`; `tests/test_mutation_script.py::test_a_function_is_recorded_only_when_every_mutant_left_on_its_changed_lines_is_a_named_equivalent` |
| M8 | handoff: Mutation gate lessons | Survivor lines: awk '/^ connectors\//{print; getline; print; getline; | delete | obsolete: `mutation.py --lines` lists each survivor by file:line itself |
| C1 | CLAUDE.md: Working rules | Domain session (Phase 5.7): read docs/ROADMAP.md Phase 5.7 | keep | Phase 5.7's sessions; delete proposed when 5.7 work is over (the user decides: CLAUDE.md) |
| C2 | CLAUDE.md: Working rules | CI green (gh run list) before any merge. | keep | a solo repo can't require its own review; the user's merge approval is the control. The structural-cause half is the ledger's (`tests/test_retro_ledger.py::test_the_prose_only_fixes_never_grow`) |
| C3 | CLAUDE.md: Working rules | One phase per session. Finish the phase, verify | check | `tests/test_plan_steps.py::test_every_session_note_names_its_plan_steps_and_the_stop_rule`; `tests/test_plan_steps.py::test_every_part_of_a_note_says_its_own_wall_clock` — the note is checked; stopping for `/clear` stays conduct |
| C4 | CLAUDE.md: Working rules | Never start the next phase without the user's | keep | the user's sign-off; no check can see it |
| C5 | CLAUDE.md: Working rules | "Done" requires a committed test run or eval | check | `tests/test_plan_steps.py::test_every_session_note_states_each_regression_gate` |
| C6 | CLAUDE.md: Working rules | Measure before changing: every phase must not regress | check | `tests/test_suite_inputs_unchanged.py::test_changes_name_only_pinned_cases` — the golden; CI's $0 suites run `--fail-under 1.0` |
