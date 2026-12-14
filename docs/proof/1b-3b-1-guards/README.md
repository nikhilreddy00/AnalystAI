# 1b-3b-1 guards: proof

The guards from 1b-3b-1's retro, in the order of what they cost that session.

## 1. The hook runs every test that imports a changed module (PR2-04)

Red: `test_a_push_runs_every_test_that_imports_a_changed_module`,
`test_a_changed_package_init_runs_every_test_under_the_package` and
`test_the_hook_runs_the_changed_modules_importers` failed on `importers` missing from
`scripts/push_checks.py` and from the hook. Then green: 41 passed.

Replayed on 1b-3b-1's own diff (`9dee2a4..1505506`):

- **First draft, every importer:** 53 of 133 test files, including `tests/test_read_gate.py`.
  32 came in only because a message in `agents/analysis_agent.py` changed. On the Mac, `-n 8`:
  `3054 passed, 245 skipped, 3 xfailed … in 643.50s (0:10:43)`, close to the whole suite.
- **Second draft:** a test runs only if it imports the changed module and names a top-level
  definition whose code changed (`changed_defs`, from the AST, so moved lines and comments don't
  count). Red: `test_an_importer_runs_only_when_it_names_a_changed_definition` and
  `test_the_changed_definitions_are_read_from_the_code_not_the_lines`. Then green: 44 passed.

```
agents/analysis_agent.py ['run_analysis_agent']
api/rate_limit.py ['ROUTES']
api/routes/imports.py ['MAX_REFRESHES', '_FULL', '_YOURS', '_slot', '_start', 'create_import', 'refresh_import']
memory/session_store.py ['InMemorySessionStore']
sandbox/executor.py ['E2B_ERRORS', '_unavailable', 'log', 'run_code']
19 True
```

  19 files, still including `tests/test_read_gate.py`:
  `946 passed, 50 skipped, 2 xfailed … in 329.78s (0:05:29)`.

That's about 3 minutes more than the old hook for a branch like 1b-3b-1, and nothing for a branch
that changes only docs or tests. The alternative was a red CI run (~24 min) plus another push.
Choosing the tests takes 0.3 s.

## 2. Every test is bounded at 300 s (P58-107)

Red: `test_a_hung_test_fails_instead_of_hanging_the_run`, `assert '' == '300'`. Then green.

A test that awaits an `asyncio.Event` for ever, run under the repo's config:

```
E           Failed: Timeout (>300.0s) from pytest-timeout.
FAILED ::test_waits_for_ever - Failed: Timeout (>300.0s) from pytest-timeout.
1 failed in 300.32s (0:05:00)
```

The mutation runs keep their own bound: pytest-timeout reads `PYTEST_TIMEOUT` before the ini
value (`get_env_settings`), and `tests/test_mutation_script.py` still passes.

## 3. A shared limit says what a few users can do to the rest (P58-105)

A judgement call for the reviewer, so it lives in `CODING_STANDARDS.md`, not in a check.

## 4. The ledger's summary prints its own fix

With the C0 count planted one short, the test now says:

```
E       AssertionError: paste these rows into the summary table:
E         | C0 | 154 | 40 | 53 |
```

On its first real use in this branch, it printed `| D | 4 | 0 | 12 |` when PR2-04 got its check.

## Tests changed

- `pyproject.toml::tool.pytest` (pytest options): adds `timeout = 300`, a bound on every test. It changes no assertion: a test that passed still passes unless it runs for more than 5 minutes, which CI's run on this branch checks.
- `tests/test_push_checks.py::<module>` (module changed): six tests added, none changed.
- `tests/test_retro_ledger.py::<module>` (module changed): `UNENFORCED` goes from 76 to 75 because PR2-04 got a check. This is the ratchet going down, as its docstring says.
- `tests/test_retro_ledger.py::test_summary_counts_match_the_rows` (body changed): the same `got == want` assertion, now with a message that prints the corrected rows. Not weaker.
