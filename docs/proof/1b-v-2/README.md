# Part 6c-fixes-1b-v-2: proof the new checks fail when they should (2026-12-12)

This part changes no product code (scripts/, tests/, docs/, the hook), so nothing a user sees moved
and there is no `scripts/live_check` run. The proof is each check run for real on AWS (m6a.2xlarge,
`taskset -c 0-3`, CI's four databases): red on the commit before its code, red on its plants, green
on the branch.

## 1. Red before the code, green after

[red.txt](red.txt): at faf6758 (tests only) the three new tests fail: the rate (no `merges`), a changed
`.ts` test (no finding), the hook's base (no fetch). At 2335b36 the prose audit's test errors (no
`docs/prose_audit.md`). At the branch head: every touched test file green.

## 2. The checks on their plants

[plants.txt](plants.txt):
- CHANNELS (`tests/test_channels.py`): four ways to call the reader's child that the table doesn't
  list (an import, a module attribute, a getattr by name, a module-level alias), a row no code backs,
  a ✓ naming a missing test or file, an empty Test cell, a status off the list: each red, by name.
- the prose audit (`tests/test_prose_audit.py`): a new rule not audited, a rule deleted while its row
  still says keep, a check naming no test, a verdict off the list: red; a rewrapped rule: green.
- a changed `.ts` test is a finding (`tests/test_evidence.py::test_a_changed_frontend_test_is_compared_whole`),
  and the `DATA` constant it rests on is outside the function-hash mutation gate, so it was mutated by
  hand (`scripts/mutation.py --plant`): dropping the new alternative, and the frontend path
  unanchored: each caught.

## 3. What the rate says today

[rate.txt](rate.txt): `scripts/nightly.py`'s block on main's history.

## Tests changed

- `tests/test_reader_guards.py::<module>` (module changed): `_READ_UNTRUSTED_CALLERS` moved to docs/channels.md, checked by tests/test_channels.py; the module imports the moved scanner
- `tests/test_reader_guards.py::_reader_references` (body changed): the scanner moved to scripts/references.py unchanged (its csv special case the `own` parameter); this is now a one-line call
- `tests/test_reader_guards.py::_reader_references` (check removed): its `assert files` moved with it into scripts/references.py::references
- `tests/test_reader_guards.py::_reader_references` (early exit): the one-line call returns the moved scanner's result
- `tests/test_reader_guards.py::test_a_new_way_into_the_readers_child_is_seen` (deleted): moved to tests/test_channels.py::test_a_caller_with_no_row_fails, its two plants kept and two added
- `tests/test_reader_guards.py::test_every_way_into_the_readers_child_is_on_the_channels_list` (deleted): moved to tests/test_channels.py::test_every_guarded_functions_callers_are_its_rows_and_each_check_exists, the list now docs/channels.md
- `tests/test_retro_ledger.py::_checks_exist` (check removed): its checks moved to scripts/references.py::missing_checks (one reader, shared with the channels and prose-audit tests); it asserts that list is empty
