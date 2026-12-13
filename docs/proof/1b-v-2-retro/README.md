# Proof: 1b-v-2 retro fixes (branch `5.8c-1b-v-2-retro`)

Three of the retro's six findings were repeats (D1-59 the 10th time, the first-match class, P58-37
the third). Their shared cause: each check read a stand-in for the truth. What each now reads, and
how it was shown red then green, on AWS (`red.txt`) and on the real data:

1. **Wall clock** (D1-59): the session, not git's commits. On the real transcripts,
   `ledger.py --wall-clock main 5.8c-1b-v-2` prints
   `Wall clock: 2.5 h (session start 2026-12-12 17:05 → merge 2026-12-12 19:35)`: the brief arrived
   17:05 (transcript), the PR merged 19:35 (GitHub). The old tool said 0.6 h; the note added a typed
   "~6 h", false. Plants in `tests/test_wall_clock.py`: the real 1b-v-2 sequence (17:05, not the
   14:12 merge before a 2.5 h idle gap), another branch's lines, an 89 vs 90 min pause, UTC vs local,
   text after the line, both merge subjects in a scratch repo, transcripts with bad lines, an old
   file, a subagent folder, another repo's folder.
2. **Every Part checked** (P58-102): a good Part followed by a bad one in the same note fails on
   the second; which Parts must exist comes from git's merges (`merged_branches`), not the notes.
3. **Imports** (P58-37): the editor's `reportMissingImports` is off; `tests/test_imports_resolve.py`
   checks every absolute import in 239 tracked files (in functions too) in CI, red on a planted
   `import nosuchpkg` in a function and `from sqlalchemy.nope import x`. The hook now dates any
   change in `[tool.pyright]` (red on a new key in a scratch repo).
4. **Remote runs** (P58-103): run.sh returned in 2 s on AWS (the 1b-v-2 suite held ssh 48 min); the
   host re-armed its own +15 min stop after each run (`shutdown --show`); `hours.sh` sums its boots.

## Tests changed

- `tests/test_plan_steps.py::<module>` (module changed): WALL accepts the new `session start` form beside the frozen `first commit` one; per-Part checks and the merge count added (nothing loosened)
- `tests/test_prose_audit.py::bullets` (body changed): the section start must occur once (stricter: a twin header fails, it was read as the first)
- `tests/test_push_checks.py::test_the_hooks_secret_scan_never_scans_nothing_and_runs_cis_version` (check changed): `in (x or "")` instead of `in x`: the same assert, typed (a None now fails the assert, it raised TypeError before)
- `tests/test_readme_domains.py::test_the_readme_domain_lists_match_the_reports` (body changed): the domains block must occur once (stricter)
- `tests/test_wall_clock.py::<module>` (module changed): the old line regex kept for Parts before 1b-v-2 (frozen history); the new whole-line form for Parts naming their branch
- `tests/test_wall_clock.py::test_each_new_parts_wall_clock_names_real_commits` (deleted): replaced by test_every_parts_wall_clock_is_the_tools_line_and_true, which no longer skips a Part whose line doesn't match and checks the end against the Part's own branch
- `tests/test_wall_clock.py::test_the_line_is_the_span_of_its_commits` (deleted): wall_clock now takes the session start and end (the old first→last-commit form was the stand-in); replaced by test_the_line_runs_from_the_session_start_to_the_merge_in_the_commits_zone and the session/git/transcript tests
