# Part 6c-fixes-1b-3b-2-4 retro: proof (2026-12-16, branch `5.8c-1b-3b-2-4-retro`)

The 1b-3b-2-4 retro's environment fixes, then an audit round. Every new test was red at its own
commit and green after its fix: [red.txt](red.txt). Every fix has a plant its test catches:
[plants.txt](plants.txt).

- **The image** ([dockerignore.txt](dockerignore.txt)): `.dockerignore` holds `.gitignore` by
  meaning, a pattern git matches at any depth written `**/` (docker matches a bare one at the
  root only). The build context went from 7.8 GB (`.live/`, the test databases' data and password
  files) to 22 MB, then to 6.8 MB after the `**/` rewrite.
- **The whole stack** ([compose.txt](compose.txt)): `scripts/compose_check.sh` builds and starts
  compose as a user does, in CI on every run. On main it failed (qdrant unhealthy). On the branch
  it passed on AWS in 75 s. It refuses to start with under 10 GB free and leaves no images behind.
- **Shell writes by outcome** ([hook.txt](hook.txt)): `scripts/hooks/shell_writes.py` blocks any
  repo file a shell command changed, however the command was spelled, and names the kept copy to
  restore it from. Shown live: a `perl -pi` blocked and restored; `git restore` and `git stash`
  told as context.

## Tests changed

- `tests/test_mutation_script.py::test_a_plant_must_match_exactly_once` (check changed): a plant
  that doesn't match once now raises `ValueError` instead of `SystemExit`, so `--plants` reports
  that row as ERROR and goes on (R3). The match itself is checked as before.
- `tests/test_read_gate.py::<module>` (module changed): tests added (healthchecks, the compose job,
  disk and images, `.dockerignore`, the sampler, the fake-docker compose failures); none removed
  or loosened.
- `tests/test_shell_writes.py::<module>` (module changed): the file's git now runs as on CI (no global or system config, no identity guessed from the account or host), and the temp repo holds its own identity instead of `-c` on each call. A commit there had passed on the Mac's identity and failed in CI. No assertion loosened.
- `tests/test_retro_ledger.py::test_every_retro_commit_changes_the_ledger` (body changed): git's
  short hash grew from 7 to 8 characters as the repo grew, so the grandfathered 7-character ids
  stopped matching and three old commits failed. It now reads full hashes and matches the
  grandfathered ids by prefix; the same commits are checked, none newly exempt.
- `tests/test_public_http.py::test_every_outbound_http_goes_through_the_guarded_client` (body changed): the guard is for product code and now skips `docs/` as it skips tests, scripts and
  evals. This Part's `plants.py`, a literal list `--plants` reads and never runs, quotes the api's
  healthcheck (`urlopen`) as a plant's text. No product file is newly exempt.
- `tests/test_retro_ledger.py::<module>` (module changed): the row-length test added (R5); none
  removed or loosened.
- `tests/test_shell_edit_hook.py::<module>` (module changed): cases added (heredoc commit
  messages allowed, a scratch script read as code); none removed or loosened.
