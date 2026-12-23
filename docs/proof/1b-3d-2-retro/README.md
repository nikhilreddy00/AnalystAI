# Retro 1b-3d-2: six repeats fixed at the rule's input

Each of this session's slips repeated a ledgered row. The old fix had left the rule's input kept
by hand (a decorator on one function, a check in one script, a list copied three times, a typed
line). Each claim below has its artifact.

| # | Claim | Artifact |
|---|---|---|
| 1 | P58-127: the guards run in their own call before anything slow (9 files, 37 s measured). The long call keeps the contract gates, so it never runs bare, and takes every test naming a changed doc by its path, name or quoted folder, derived (a test reaching its doc by a glob, an f-string or an imported constant isn't picked; the note guards run first anyway). The pick ran first in a first draft and took 285 s (22 files): too wide to be fast. A conftest edit is said before it starts. | plants s1–s4; the timed push below |
| 2 | P58-126 (P58-137 folded): `csv_connector.py`'s child-only functions (the one file with a reader child) are derived from the calls (today `_said`, `_shape_of`, `_bytes_of`, each called in a test's process). A new one with neither a decorator nor such a test fails. `--check` refuses a gate key mutmut no longer mutates. | plants c1, g1, g2 |
| 3 | PR26-02: `up.sh` refuses a linked worktree before any port, naming the main checkout. | plant u1 |
| 4 | D1-59: `ledger.py --wall-clock` needs no base (origin/main). The check's failure prints the tool's line. | plant w1; this Part's line came from it |
| 5 | P58-124: pip-audit's ignores live once (`AUDIT_IGNORES`), with reason and review day. CI and the hook run `push_checks.py pip-audit`, and a passed day stops the audit. All three reviewed 2026-12-23: none has a reachable fix. | plants a1–a4; [reviews.txt](reviews.txt) |
| 6 | semgrep left the handoff's bar, with its reason and its one gap (`p/typescript`). | `docs/handoff/phase5_8c.md` |
| 7 | The four reviewers' findings (0 security majors), each red first: `--check` asks a file whose own gate keys changed (main's stale `_gate` key deleted); the audit's exit pinned and its days parsed as dates; `readers` tested end to end; a base starting with `-` refused; `up.sh`'s git-dir inputs fail closed; the child-only test counts real calls. | plants r1–r9 |
| 8 | The post-green audit's 11 blind holdouts, all of which survived: the hook now runs under test (`tests/test_pre_push_runs.py`: stub tools log each call, checked in order), and each of the other survivors has a test. The class's fix (generated mutants on changed tooling lines in CI) is the next PR. | plants h1–h11 |
| all | 33 of 33 plants caught | [plants.txt](plants.txt) |

The timed push is in [push.txt](push.txt).

## Tests changed

- `tests/test_push_checks.py::<module>` (module changed): new constants `NOTE_GUARDS` and `CONTRACT_GATES` and the helpers `_call` / `_fast` for the hook's new first call. Nothing removed.
- `tests/test_push_checks.py::_always_run` (body changed): it reads the long call by its continuation lines (`_call`), not up to the next `fi`. The long call no longer holds the guards, so the `fi` bound would read past it.
- `tests/test_push_checks.py::_always_run` (early exit): the same rewrite: it returns `_call`'s result.
- `tests/test_push_checks.py::test_the_pre_push_checks_its_ports_first_and_always_runs_the_tree_guards` (body changed): the guards moved out of the long call into `guards=` (the fast call), so membership is read there.
- `tests/test_push_checks.py::test_the_pre_push_checks_its_ports_first_and_always_runs_the_tree_guards` (check changed): it now asserts `TREE_GUARDS + NOTE_GUARDS` in `guards=`, a superset of the old check. Order and the long call's gates are in the new test beside it.
