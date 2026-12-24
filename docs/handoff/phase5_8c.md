# Phase 5.8c handoff: the work left, in order (written 2026-11-24)

**Why this file exists:** 5.8c ran past 20 h in one session. On 2026-11-24 the user split what was left into
parts, one fresh session each, in the order below. **Start every session by reading this file**, do only the
next unchecked part, tick it here in the part's last commit, and stop. Don't start 5.8d (Snowflake + BigQuery)
until every part here is ticked and the user signs off.

**State at handoff:** branch `5.8c-imports`, head `a76d61b`, not pushed and not merged. Everything is built
(uploads to 100 MB, Stripe and Shopify imports with Refresh, oracle, matrix, canary sinks, paid E2E k=1, live
check, README, ADR, audit pass 1); see `docs/baselines/phase5_8c.md`. The 5.8 status rows in CLAUDE.md and
ROADMAP say "built, finishing in parts" until Part 5.
`docs/mutation/gate.json` has uncommitted rows from an earlier partial `--record`: leave them, the next
`--record` rewrites them; the equivalents you add go in that file.

## Standing rules (unchanged; also in CLAUDE.md and the user's brief)
- Never commit keys, tokens or connection strings; keys stay in the gitignored `.env`, never pasted in chat.
- Repo files change only through Edit/Write (hook `scripts/hooks/shell_writes.py` blocks any file a shell changed).
- No `pkill -f`. Stop stacks with `scripts/live_check`, databases with `scripts/test_dbs.sh down`.
- Run tests as their own step, then commit (a piped pytest followed by a commit is refused, P58-32).
- Never push with `--no-verify`. CI green (`gh run list`) before any merge. The user approves every merge.
- Eval cap $2.50 per part that pays: ask at $2.20, hard stop at $2.35; estimate first, `--max-usd` ≈ 1.3×.
- PRs through `mattpocock-skills:pr`; the body ends with "🤖 Generated with [Claude Code](https://claude.com/claude-code)".
- **Proof before trust (user, 2026-12-09):** green tests are not the evidence. Every part's PR shows its
  change working on the real stack (`scripts/live_check`, $0 unless a question is asked): a screenshot of
  what the user sees, or the request and response from the live API, before and after. Test counts come
  second. A behaviour no user can see (a lock, a bound) is shown by its live effect (the 503 a held lock
  causes), never by naming its test. Proof files go in `docs/proof/<part>/`.
- **Evidence is checked (1b-v-1):** the pre-push hook and CI run `push_checks.py evidence`. A change to a
  test that was already there needs its reason line in `docs/proof/<part>/README.md` → `## Tests changed`
  (the tool prints the lines to paste: after the last test commit run
  `uv run python scripts/push_checks.py evidence HEAD` and paste its `` - `key` (kind): <why> `` lines
  as they are, then write each `<why>`; its kinds, never your own words, are what it matches);
  product code needs a proof file the branch added in that folder;
  every branch adds its `docs/follows.md` row. The PR body's Evidence and "Tests changed" copy that README.

## Mutation gate: lessons from this session (read before Parts 1–2)
- Never wrap a run in `caffeinate` (P58-58, recurred in 1a-r2a): it is a SIP binary and drops
  `DYLD_LIBRARY_PATH`, so SQL Server's driver loses OpenSSL and the stats phase dies. `scripts/live.py`
  already holds the Mac awake beside the run (`caffeinate -i -w <pid>`); `tests/conftest.py` refuses
  a run whose path was dropped.
- Set `LIVE_MAX_MINUTES` (the script's default is 120) and `ENCRYPTION_KEY=x` only to override: since
  1b-3a a `--record` asks 600 min and every child gets the key itself.
- Nothing that runs containers or memory probes beside a gated run (suite or record; P58-83): a
  reviewer's Linux probes in colima OOM-killed SQL Server mid-preflight. Read a red preflight against
  `docker events --filter container=aai-mssql` before fixing anything.
- Take the function list from `uv run python scripts/mutation.py --check origin/main`'s printed `run:` line, never
  by hand (a hand list missed `Role.reads` and `detect`).
- Narrow runs (`--tests`, no `--record`) find survivors fast. Leave `tests/test_oracle.py` and
  `tests/test_properties.py` out of them: the oracle is ~6 of the 8.5 min the narrow files take, and a
  4 h narrow run with it never finished (its results are lost when it's cut). Since 1b-3a the script
  refuses them there.
- Only survivors can be named in `gate.json` (`{old, new, n, reason}`, the exact lines from the log);
  timeouts and no_tests count as unexplained.

## Parts (in order)

### [x] Part 1a: close the survivors in `connectors/imports.py`
Done 2026-11-24 (`8464f10`): 35 survivors → 11 killed by three tests in `tests/test_import_stripe.py`,
24 named in gate.json; the rerun at 8464f10 says "24, 24 of them named equivalents". Left for Part 2: 6
timeouts (`_gql` mutmut_39; `_shopify_orders` 92, 99, 124, 175, 181). A `--lines` run passes them, but
`--record` counts a timeout as unexplained, so `_gql` and `_shopify_orders` won't record until those
mutants fail fast (`mutmut show` each in the run's worktree while it runs).

- Input: the narrow run started 2026-11-24 ~14:45 (both runs in one background job):
  `/private/tmp/claude-501/-Users-uvnikhil-Projects-AnalystAI/fc4cf7d6-bfe9-4056-9507-1da101118e31/scratchpad/narrowA.log`,
  full output in `.live/mutation-a76d61b-*.log` (newest). If neither exists (reboot), rerun it:
  `LIVE_MAX_MINUTES=150 ENCRYPTION_KEY=x uv run python scripts/mutation.py <the imports.py names from --check's run: line> --lines 4ca1bad0318180ba4159959f2e672bc67b9a841f --tests tests/test_import_engine.py tests/test_import_stripe.py tests/test_import_shopify.py tests/test_imports.py tests/test_imports_audit.py tests/test_connect_matrix.py tests/test_stripe_exports.py`
- Each survivor: a test that kills it (red first) or a named equivalent with its reason. Expected equivalents
  from narrow run 1: `get_json`'s "get" method (httpx upper-cases); `fetch`'s header-case mutants
  ("STRIPE-SHOULD-RETRY", "RETRY-AFTER") and "XXXX" as the retry-after default; `refresh` break→return and
  lost=None; `Table.frame` `truncated` None/True (`QueryResult.frame` ignores it); `_stripe_auth` and
  `X-Shopify-Access-Token` header case; `_stripe_test` `what="Account"` and `_stripe_auth(None)`;
  `_stripe_check` and `stripe_money` "XXXX" defaults. Check each against the new log; never name one unread.
- Done when: a narrow rerun of the same functions shows 0 unexplained survivors; committed.

### [x] Part 1b: close the survivors in the reader (`connectors/csv_connector.py`, `connectors/base.py`)
Done 2026-11-24 (`87ad07e`, `84848f3`): 64 survivors → 47 killed by tests in `tests/test_reader_refusals.py`
(CSV and parquet cell bounds, the parquet footer's unpacked size, the nested bound, leading zeros re-read in
six layouts, the decimal mark, low_memory, JSON dtype and its ValueError), 3 gone with the dead `utf-8-sig`
codec line (pandas drops a BOM itself), 13 named in gate.json (a 14th, on the codec line, went with it).
The rerun at 84848f3 says "13, 13 of them named equivalents", 0 timeouts. Hashes for
`_read_text_table` are stale after that line's change: Part 2's `--record` rewrites them.
- Input: `narrowB.log` beside `narrowA.log` (same job, runs second). Rerun command as 1a with the reader
  names (`normalize_frame sources_table _first_lines _layout _read_text_table _json_records _readable_size
  _read_parquet _read_bytes`) and `--tests tests/test_reader_refusals.py tests/test_connectors_sources.py
  tests/test_share_links.py tests/test_sources_readme.py tests/test_ingestion.py tests/test_imports.py
  tests/test_big_uploads.py`.
- Expected equivalents: `_json_records` "UTF-8" ×2 (codec names ignore case); `sources_table` `[+1]` and
  `split(None)`; `_first_lines` head-size / `size > len(text)` mutants if they still survive.
- Done when: as 1a; committed.

### [x] Part 2: the full gate, recorded
Done 2026-11-24 (`9e6051b`, `716acd2`, `7d5f055`): Part 1a's 6 timeouts were loops. 5 `_shopify_orders`
mutants re-asked one page forever (a real hang: a vendor repeating or dropping a cursor, the lines loop
unbounded) → `_cursor` refuses a missing or repeated cursor as `schema` (4 red-first tests); `_gql`'s
inverted throttle check slept 2 s × 30 per test → the conftest sets `THROTTLE_WAIT_S` to 0. The dead
`_first` row left gate.json. Full `--record` at 716acd2 (1 h 53 min): 1586 mutants, 28 survivors, all 28
named, 0 timeouts, 0 no_tests, 36 functions recorded; `--check main` passes. Nothing new from the oracle.
- `uv run python scripts/mutation.py --check origin/main` → copy its `run:` line; run it with `--record`, no
  `--tests`, under `LIVE_MAX_MINUTES=600 ENCRYPTION_KEY=x` in the background (~6 h, overnight).
- Survivors the narrow runs missed (reached only by the oracle or the full suite): close them as in Part 1,
  then record again.
- Done when: the record is committed and `--check main` passes.

### [x] Part 3: full suite, push, CI
Done 2026-11-24 (`14f4020`..`a13582e`): suite at a13582e with every test database up: 5008 passed,
10 xfailed, 0 failed; CI run 45547570417 (dispatched: CI runs on PRs and main only) green on a13582e.
The first suite and CI found five things, each fixed at its cause:
- the CLAUDE.md 5.8 row past the 160-character cap (`test_steering_size`);
- GitHub push protection and CI's full-history gitleaks read the tests' fake `rk_test_` canaries as
  keys: the user allowed them on GitHub; literals split at the prefix (`3607cf0`); the 13 old
  fingerprints in `.gitleaksignore` (`33f7b15`);
- a deleted import's row was never purged (`imports` outside PURGE_TABLES; the Postgres test is
  skipped without `TEST_PG_URL`, so only CI saw it): `purge_imports` in the sweep (`ead801a`);
- the "parquet long strings" bound test's reader child died on Linux with a C++ `terminate called
  without an active exception` (macOS passes): parquet now read from `pa.BufferReader`, not
  `io.BytesIO`; the child's failure prints its stdout too (`e6313b8`). A hypothesis CI's pass
  supports, not a reproduced cause: if it recurs, the stdout says read or exit.
- Mutation gate re-recorded for `_readable_size` and `_read_parquet` (106 mutants, 1 named survivor).
- Lessons for Part 4's retro line: run the suite with `scripts/test_dbs.sh up` (both misses above were
  skipped locally); `caffeinate` (a SIP binary) strips `DYLD_LIBRARY_PATH`, so a suite under it with
  the test DBs exits 4 on SQL Server's OpenSSL: run that suite without `caffeinate`.
- `uv run python scripts/suite.py` on the final commit (worktree, background, ~12 min); push (pre-push hook);
  `gh run list --branch 5.8c-imports` until green; read a red by job (`gh run view <id> --json jobs`).
- Done when: the suite passes on the final commit and CI is green.

### [x] Part 4: the baseline note and the PR
Done 2026-11-30: PR #33 open, CI green on da81bba (run 46442035529). The note has the gate, suite, CI and
wall-clock lines; its lessons are checks: `live()` holds the Mac awake beside a long run (P58-58, new) and
`suite.py` names each unset test database URL (P58-21, recurrence). Two CI reds on the PR, both fixed:
the note's wall-clock and retro-line shapes (`tests/test_plan_steps.py`: run it locally after a note edit),
and a commit subject saying "retro" without a ledger row (reworded, force-pushed with the user's approval).
**For Part 6c:** ~~the `parquet long strings` exit abort~~ done 2026-11-30, pulled forward (branch
`5.8c-parquet-exit`, ledger P58-59). Cause, from a core dump's stack: an Arrow pool thread released the
read's Python memory as the interpreter exited, and Python 3.11 ends such a thread with `pthread_exit`,
which aborts through C++ (CPython gh-87135). Fix: every read of parquet bytes stays on the caller's
thread (`memory/session_data.parquet_file` / `read_frame`), one place by an allow-list test, and a Linux
thread-count test red on the old read. Colima, 6 parallel children: main 55 / 1200 aborts, the fix
0 / 1200; CI evidence in the PR. Colima is installed here (`colima start`; mount under $HOME).
- `docs/baselines/phase5_8c.md`: the mutation gate line (mutants, survivors, named), the full-suite line, CI,
  wall clock, a Retro line for the gate lessons above (sleep and caffeinate, the oracle in narrow runs) as
  a ledger row (new or recurrence: check `uv run python scripts/ledger.py --min-recurrences 1`).
- Open the PR with `mattpocock-skills:pr`. The user approves the merge.
- Done when: PR open, CI green on it.

### [x] Part 5: after the merge
Done 2026-11-30: PR #33 merged (af8ada8), main CI green. Quick audit in the note's "Post-merge quick audit":
the five red nightlies before the merge were two things PR #33 fixed and one new: property D drew P58-18's
class past its predicate (now the class; both nightly examples pinned for 6a). P58-21 recurred (2 → 3); the
pre-push warning names failed tests. Status rows set.
- Quick audit on main (report + recurrences), per the user's rule. Set the 5.8 rows in CLAUDE.md and ROADMAP
  to "5.8c ✅ <date>, PR #<n>". Say "Phase 5.8c done"; remind the user to type `/retro` and to delete the
  analystai-seed Stripe test key.

### [ ] Part 6: senior review and retest of each source, one source per session, before 5.8d
The user's rule (2026-11-24): one source at a time. For each: a senior-developer review of that source's code,
commits and PRs with every review skill and open-source tool, then tests and a paid eval of that source. Any
bug: plan mode, research, the efficient fix at its cause (red test first, ledger row). Move to the next source
only when this one meets its bar. One branch and one PR per source (`5.8c-review-<source>`), merged before
the next starts.

**The bar for each source (all must hold):**
- 0 open findings at major or above from: a senior audit (normal inputs, real failure modes), `code-review`
  (high), `pr-review-toolkit:silent-failure-hunter`, `pr-test-analyzer`, `security-review`,
  `type-design-analyzer` where it holds state; tools: zizmor, actionlint, gitleaks 8.30.1 full
  history (the pre-push hook scans each push's commits), pip-audit (`push_checks.py pip-audit`; install the missing ones first; 5.8c's audit skipped them).
  semgrep left the bar at retro 1b-3d-2: run by hand, two failed invocations and no finding on
  changed lines; gitleaks, ruff's `S` rules (product code) and the reviewers cover its rules. Not
  covered: its `p/typescript` (the frontend has eslint only). A plan that wants it adds it to CI,
  and `test_every_ci_check_runs_in_the_hook_or_says_why` then makes it run here too.
- Its rows of `tests/test_oracle.py` and `tests/test_connect_matrix.py` green; its own tests green.
- Its paid E2E cases pass at k=1 (any failure: fix, then k=3 on that case); spend within the cap.
- Mutation `--check origin/main` passes on what the fix touched.
- A live browser check of the source at 1440 px (the user watches, doesn't click).

**Time budget (retro 6b: 6a and 6b each took about a day, first commit to merge; 6b had seven
context resets):** ≤ 10 h first commit to merge. Say the hours at each step gate. ROADMAP 5.7's
breaker applies (past 50% before the paid run, or a projection past 1.2×). **Findings breaker:**
when the review's table holds more than 10 findings at major or above, commit the table, stop, and
fix them in the next session as their own part (e.g. "6c-fixes"). The part's note section says its
`Wall clock:` (`tests/test_plan_steps.py`).

Order:
- [x] **6a Stripe** (done 2026-12-02, branch `5.8c-review-stripe`; `docs/baselines/phase5_8c.md` → Part 6a), with the open rows it owns: P58-46 (subscription item rows counted as subscriptions),
  P58-47 (money summed across currencies), P58-51 (a table's stale / cut / empty state never reaches the
  analysis; shared with Shopify, fixed once here). All three are pinned xfail-strict in
  `tests/test_import_answers.py`. E2E cases e2e-105..108 (2 of 4 passed at handoff).
- [x] **6b Shopify** (done 2026-12-03, branch `5.8c-review-shopify`; `docs/baselines/phase5_8c.md` → Part 6b):
  P58-47 and P58-51 checked for orders (multi-currency shops; the 60-day window); the
  retail pack reading the `Test` column.
- [ ] **6c Uploads at 100 MB** (CSV/TSV, xlsx, JSON, parquet; the must-read corpus; `peak_mb()` bounds).
  6c-1 done 2026-12-04 (branch `5.8c-review-uploads`): 21 findings at major or above (U1–U21, 4 blockers)
  tripped the findings breaker; table in `docs/baselines/phase5_8c.md` → Part 6c.
  - [ ] **6c-fixes** (next session, plan mode first): U1–U21 at their causes, starting with the P58-39
    recurrence (one bound per parser, on what it builds); then the plan's 6c-3 read receipt and 6c-4.
    Split by the budget breaker (user, 2026-12-04): **1a** (group A + U19 + u1), **1b** (read gate, rate
    limits, hash-first dedup, U20), **2** (layout, values, minors, receipt, paid run, live check).
    - [x] **1a**: built (496f8cb, then R1–R4 fixed); its review found 13 at major or above (table in
      `docs/baselines/phase5_8c.md` → Part 6c-fixes-1a); the cause and R5, R6, R8, R10–R14 fixed in
      1a-r2a.
    - [x] **1a-r2a** (done 2026-12-05, `docs/baselines/phase5_8c.md` → Part 6c-fixes-1a round 2): every read
      of untrusted bytes runs in a forkserver child the OS bounds (P58-39's rule now bounds the resource,
      not a model of the parser); every caller through it; the xlsx pre-pass deleted; the guard
      `tests/test_reader_guards.py`.
    - [x] **1a-r2b** (done 2026-12-07, `docs/baselines/phase5_8c.md` → Part 6c-fixes-1a-r2b): the
      parser guard an allow list by module of origin across every product file, every import judged;
      each counter tested on its ordinary-but-too-big shape or deleted (Q3); R7 and R9 rebuilt and
      claimed; `_said` walks the whole chain; the `-m perf` test run alone.
    - [x] **1b-1** (done 2026-12-08, `docs/baselines/phase5_8c.md` → Part 6c-fixes-1b-1): U20 (14 packages,
      pip-audit blocking in CI and the hook), U21 (a re-upload answered from its hash, never read), P58-86's
      three bounds (the sandbox's output at the stream on every channel plus a kernel guard; the briefing built
      in the API; column names bounded in total), each above a measured must-pass case.
    - [x] **1b-2** (done 2026-12-08, `docs/baselines/phase5_8c.md` → Part 6c-fixes-1b-2): one reader child
      a host (an `flock` in `session_data/`, polled on the loop), fair across users (FIFO per user,
      round-robin); the queue bounded for request reads (16 reads, 1 GiB, 5 a user, 120 s wait: a 503
      in words), background reads counted and waiting; rate limits on an allow list (`ROUTES`), a 429
      in words with Retry-After; 1a-r2a's minors; README 6 GB beside the measured 3.3 GB peak. Merged PR #46
      (c07bf7f); its live proof (the 429 and the 503 in the upload panel, a held lock's queue draining)
      in `docs/proof/1b-2/`.
    - [ ] **1b-v: verification you can trust** (next, before 1b-3; plan mode first; user, 2026-12-09).
      Why: agents write tests that pass on their own bugs (EvilGenie, BaitBench), and our own record
      agrees: D1-38 recurred 17 times with its fix kept as prose (the CHANNELS table), and in 1b-2 a test
      compared Retry-After against the same wrong number it checked. The model is Lauren Tan's ("All Code
      Is Slop (Except Mine)", AI Engineer 2026-11-14: ~11,000 PRs a month, ~0.5% reverted): every
      mistake becomes a check, never a prompt; reviewers read evidence, not diffs; prose last, and eval'd.
      Build, each with a red test and ≥ 2 plants:
      1. **Weakened-test report** (`scripts/push_checks.py` + CI, a new CI step also in `.githooks/pre-push`
         and CI_STEPS): on `main...HEAD`, list every pre-existing test deleted or renamed, newly skipped,
         xfail'd or `pytest.importorskip`'d, and every `assert` removed or loosened (a literal replaced,
         `==` → `in`/`>=`, a `match=` dropped), by AST, not grep. The list goes into the PR body under
         "Tests changed", each with a reason; an unexplained one fails the PR check.
      2. **Proof in the PR**: `mattpocock-skills:pr`'s Evidence carries the live-stack proof (standing
         rule above); a check that a PR touching product code links a `docs/proof/<part>/` file.
      3. **CHANNELS rows are checked, not read** (D1-38's prose fix → a check): the plan's CHANNELS table
         is committed (`docs/channels/<part>.md`); a test parses it and fails when a ✓ row names a test
         that doesn't exist, or a guarded function has a caller the table doesn't list.
      4. **Revert rate measured**: `scripts/nightly.py` prints, per merged PR, the later commits that
         revert or fix it (`Revert`, a ledger recurrence naming its part), and the rate over the last 30
         days; the baseline's Gates line states it.
      5. **Prose audit** (last, smallest): each standing rule and handoff "Don't repeat" line sorted into
         delete / already a check / make a check / keep (Tan's text-debt audit); the "make a check" ones
         become 1b-3's or a later part's items, not prose.
      Done when: each check red on a planted weakened test (a deleted assert, a new skip, a loosened
      match), a missing proof, a CHANNELS row naming no test; green on main; its own PR carries live proof.
      Split at its plan (budget breaker set up front, user-approved plan 2026-12-09):
      - [x] **1b-v-1** (done 2026-12-09, `docs/baselines/phase5_8c.md` → Part 6c-fixes-1b-v-1): items 1–2 and
        the follows rows. `scripts/evidence.py` (`push_checks.py evidence`, first in the hook, CI on the PR's
        own head): in a test file that already existed a change is free only on a closed list, any other
        is a finding by kind, explained by a line the branch adds to a `docs/proof/<part>/README.md`
        `## Tests changed` section (exact set); product code needs a proof file the branch added there;
        every branch adds a `docs/follows.md` row. Canary: ci.yml's exact command on plants, in pytest.
      - [x] **1b-v-1 retro** (2026-12-09, `docs/baselines/phase5_8c.md` → Part 6c-fixes-1b-v-1 retro):
        `evidence.py` and `ledger.py` gated; `scripts/holdout.py` (blind plants by name, `prs N`); `live()`
        ends on its exit code; the wall clock from git (`ledger.py --wall-clock <base>`).
      - [x] **1b-v-m** (done 2026-12-12, PR #50): close the evidence gate's mutation survivors as Parts 1a/1b closed
        the reader's. Split m1/m2 at its plan (estimate 7.5 h vs 5 h, user 2026-12-09); branch
        `5.8c-1b-v-m`, NOT pushed (the hook's `--check main` refuses the changed GATED functions until
        the record).
        - [x] **m1** (done 2026-12-09, `docs/baselines/phase5_8c.md` → Part 6c-fixes-1b-v-m): 235 survivors
          → 15, all named in gate.json; 5 gaps fixed (F1–F5) + the review's major (data moved out of
          reach); dead branches deleted; blind plants 10/10; proof in `docs/proof/1b-v-m/`.
        - [x] **m2** (done 2026-12-12 on AWS, `docs/baselines/phase5_8c.md` → part m2): 15, 15 named;
          gate.json d730142; orjson pip-audit ignores (review 2026-12-26). Found on the way, own items
          later: the reader's "read memory" bound fails on an 8-CPU host; the AWS MySQL collation.
          The steps it ran:
          1. `eval "$(scripts/test_dbs.sh up)"`, then in the background:
             `LIVE_MAX_MINUTES=600 ENCRYPTION_KEY=x uv run python scripts/mutation.py <names> --lines
             0688f715c528a25ebba731baf96b37ad9ae7ff70^ --record` with NO `--tests` (it finds the 112
             caller files itself; `--tests tests/test_evidence.py` is refused). Names: `PYTHONPATH=.
             .venv/bin/python -c "from pathlib import Path; from scripts.mutation import _defs;
             print(' '.join(n for n,_ in _defs(Path('scripts/evidence.py').read_text())))"` (40, with
             `_NoMessages.visit_Assert`). ~2 h; past 3 h read `--status`, don't restart. Expect
             "15, 15 of them named"; a survivor only the callers' tests show: a test, then record again.
          2. DBs down; commit gate.json; `uv run python scripts/mutation.py --check origin/main` exits 0.
          3. Proof README §1: the record and `--check` lines. Push through the hook, PR via
             mattpocock-skills:pr (Evidence = `docs/proof/1b-v-m/scores.txt`'s table first), CI green.
          4. Close: the note's Gates (record, CI), ledger P58-95 closed by the record + "Majors per
             class", test_plan_steps / test_retro_ledger / test_wall_clock, memory; "1b-v-m done".
      - [x] **1b-v-2** (2026-12-12, branch `5.8c-1b-v-2`; note in `docs/baselines/phase5_8c.md`): items 3–5, decided at 1b-v's plan debate:
        - CHANNELS: one living `docs/channels.md` (a section per guarded function: `Guarded: \`path::func\``,
          rows `| Caller | Guard | Status | Test |`); callers from `_reader_references` moved to
          `scripts/references.py` (its csv special case a parameter, a module-level reference named
          `<module>`), `tests/test_channels.py` in `SOURCE_GUARDS`; `_READ_UNTRUSTED_CALLERS` moves into it.
        - Revert-or-fix rate: `scripts/nightly.py` reads `docs/follows.md` (fix and revert follow-ups of
          feature PRs, 7-day window, feature PRs merged 7–37 days ago; reverts and fixes split, subjects shown).
        - Prose audit (`docs/prose_audit.md`): standing rules, Mutation lessons, CLAUDE.md working rules →
          delete / already a check (test named, checked) / make a check / keep; "make a check" rows → 1b-3.
        - 1b-v-1's carried limits: a modified frontend `.ts` test isn't analysed (a deleted one is); a new
          assert calling a function with side effects is free; the gate's own files (`scripts/evidence.py`,
          `push_checks.py`, `ledger.py`, ci.yml) can be edited by the PR it checks (CODEOWNERS or run
          main's copy); the hook reads the local `origin/main` (stale after a long-lived branch merges main).
    - [ ] **1b-3** (after 1b-v, plan mode first), carried from 1b-2 with their reasons, and from 1b-v-2.
      Sized at its plan (2026-12-13) at ~25 h, split by fixed cost (a proof session, a mutation record):
      - [x] **1b-3a** (2026-12-13, `docs/baselines/phase5_8c.md` → Part 6c-fixes-1b-3a): the prose
        audit's "make a check" rows: S3 (`scripts/hooks/no_pkill_f.sh`), S6 (`--max-usd` a ceiling:
        a run reserves its price), M2 (children get `ENCRYPTION_KEY`, a `--record` 600 min), M6
        (a narrow run refuses the oracle and properties).
      - [ ] **1b-3b** (~6 h as sized; ~9.25 h at its plan, 2026-12-13, so split by fixed cost):
        - [ ] **1b-3b-1** (~5.75 h, the live_check stack): the in-memory store's delete takes the
          upload lock (Postgres's already does); the executor's broad `except` → e2b's
          `SandboxException`, `AuthenticationException`, `ServiceBusyException` + `httpx.HTTPError`
          (e2b-code-interpreter re-raises raw httpx errors); P58-55's refresh cap (a 503),
          `MAX_REFRESHES = 4` unmeasured.
        - [ ] **1b-3b-2** (~10.5 h at its plan, 2026-12-13, so split by fixed cost):
          - [x] **1b-3b-2-1** (2026-12-13, `docs/baselines/phase5_8c.md` → Part 6c-fixes-1b-3b-2-1):
            P58-105: past the cap a refresh waits its turn (fair by user; the claim re-stamped
            while it waits and at its turn), the xfail-strict test passes; 1b-3b-1's carried
            items (a double release's test, the kill's log test, a kill's non-e2b error).
          - [x] **1b-3b-2-2** (2026-12-14, `docs/baselines/phase5_8c.md` → Part
            6c-fixes-1b-3b-2-2): `FORWARDED_ALLOW_IPS` passed to compose's api (loopback default;
            two proxied clients, two buckets, live); postgres `mem_limit: 1536m` + `oom_score_adj:
            -900` (an OOM inside a capped api, and the whole VM out of memory, both left postgres
            serving). Measured: one Stripe refresh at `ROW_CAP` = **+3.2 GB** in the api (the
            metadata maximum ~3.3× that), so no `MAX_REFRESHES` fits the 6 GB host: the user chose
            (2026-12-14) to fix the refresh's memory first (below), `MAX_REFRESHES` stays 4.
          - [x] **1b-3b-2-3a** (2026-12-14, `docs/baselines/phase5_8c.md` → Part
            6c-fixes-1b-3b-2-3a): a refresh keeps each record as its table's row values, one table
            at a time (the previous one's rows and frame freed first), under a bytes budget per
            table (`TABLE_BYTES` 1 GiB, provisional; past it "too large" in words, the last good
            copy kept). Mac, one Stripe refresh at `ROW_CAP`: +3,245 MiB → +321 MiB; at Stripe's
            metadata maximum +508 MiB (`docs/proof/1b-3b-2-3/mac.txt`).
          - [x] **1b-3b-2-3b** (2026-12-15, PR #60, `docs/baselines/phase5_8c.md` → Part
            6c-fixes-1b-3b-2-3b): measured in colima; api `mem_limit: 4608m`, `MAX_REFRESHES = 2`,
            `TABLE_BYTES` 288 MiB, sized from a **7 GiB** host (the user's call; 6 fits no refresh);
            one container under the limit ran refreshes, uploads and the reader child at both caps
            with `oom_kill 0`. The API's start ends a dead process's refreshes: after a SIGKILL and
            a real OOM kill the card says failed at once and the key is unlocked
            (`docs/proof/1b-3b-2-3b/`). Carried to 1b-3c: the reader child's `oom_score_adj`
            (GATED `csv_connector.py`; a child at exactly its RLIMIT_DATA beside the measured peaks
            leaves ~74 MiB).
          - [x] **1b-3b-2-4** (2026-12-16, `docs/baselines/phase5_8c.md` → Part
            6c-fixes-1b-3b-2-4): every compose service limited at 3× its measured peak (colima);
            7 GiB couldn't hold them, so the user chose the frontend built once into its image
            (compose's start-time build never worked), `WORKER_CONCURRENCY` 2, Qdrant + Ollama
            behind an opt-in `memory` profile; the README's host is the sum: **14 GiB**, 16 with
            memory (`docs/proof/1b-3b-2-4/`). Carried: Qdrant's point count stated, not enforced
            (~10,000 in 768 MiB); a report over Ollama's 2,048-token context is never remembered
            (`/api/embed` with `truncate`, or `num_ctx`); a file that OOMs the worker is
            re-claimed up to the crash cap, taking its neighbour each time, and the reap's words
            don't say memory; `/health` doesn't say whether memory is on; `pids_limit` (the
            frontend healthcheck built in its retro).
          - [x] **1b-3b-2-4 retro** (2026-12-16, `docs/baselines/phase5_8c.md` → Part
            6c-fixes-1b-3b-2-4 retro): the whole stack started in CI (`scripts/compose_check.sh`);
            `.dockerignore` holds `.gitignore` by meaning; `mutation.py --plants`; shell writes
            blocked by outcome (`scripts/hooks/shell_writes.py`), the text hook frozen
            (`docs/proof/1b-3b-2-4-retro/`).
      - [x] **1b-3c** (2026-12-18, `docs/baselines/phase5_8c.md` → Part 6c-fixes-1b-3c,
        `docs/proof/1b-3c/`): `_said` walks ExceptionGroups; a request whose client left stops
        waiting and reading (the ASGI `receive`, no poll); disk readers pass a Path opened in the
        child and `_shape` gets (columns, rows) (`_shape` +220 → +44 MiB; a waiting run's worker
        RSS withdrawn as a measure, S12); the reader child at `oom_score_adj` 1000; the guard resolves relative
        imports and refuses star imports; `nested_pytest_env` keeps `LC_ALL` and `SSL_CERT_FILE`;
        mutmut's copy checked against what tests read (P58-67's class). k reader slots moved to
        1b-3d (user, 2026-12-18).
          - [x] **1b-3c retro** (2026-12-19, `docs/baselines/phase5_8c.md` → Part 6c-fixes-1b-3c
            retro): the two property-bound tests red under `child_env()` fixed (P58-128); the
            gate's `--check` warns after every commit (`.githooks/post-commit`, P58-129); the
            ledger names the retro-line form.
      - [ ] **1b-3d** (~10 h+, re-planned at its start): hash-first refresh with a reader version per
        dataset version (one without the other re-opens the stale-reader gap); the briefing as one
        map; the langgraph bump (reproduce first); the REST source and `get_json` in the child;
        **k reader slots** (from 1b-3c: it pays its own record here). 1b-3c's follow-ups, all in
        gated code (each would have cost a record): `_validate_upload_path` inside `read_untrusted`
        for a Path (chat's switch reads an owner-checked path without it; O_NOFOLLOW covers the last
        part only); `read_untrusted`'s return typed by `shape` (overloads); the `oom_score_adj`
        write logged once when it fails on Linux; ENFILE/ESTALE said as retryable, not a bug; a
        disconnect test through the whole app stack (BodyLimit's `receive` included). From 1b-3c's
        pre-merge audit (gated text, each with its test):
        - the parent's `is_file` says an unmounted uploads volume or a symlink loop as "missing
          upload": check the user's upload root, our bug at ERROR when it is gone (test: a removed
          root gives a 500 and one ERROR line);
        - the watcher's non-disconnect answer logged at ERROR (a route broke "body read first"),
          plus a test that every route reading a file has read its body;
        - `source.absolute()` and its comment deleted (a forkserver child starts in its parent's
          directory: measured, its plant equivalent); the "said as gone" comment's overclaim; the
          watcher's log branch only a BaseException reaches;
        - the stored path out of the INFO log (a hash or the suffix);
        - pre-existing in chat.py: our bug said as a 409 "start a new analysis" (re-raise what
          isn't an IngestionError: a 500 and an ERROR log); `check_upload_owner` before the read;
        - k reader slots' queue-wait test with a request's `receive` set (no plant fails it today:
          `_gate` says its own timeout).
        Re-planned 2026-12-21 at ~28 h in four slices, one record at most each (plan:
        `~/.claude/plans/execute-part-1b-3d-of-quiet-breeze-of-ac81dbc8-b9a8-494f-b157-947ba987b2d2.md`):
        - [x] **slice 1** (`5.8c-1b-3d-1`, PR #69, merged 2026-12-21 1fcf39c1, 2.4 h of a 7.2 h
          estimate): `_READ_CPU` 60 s; Step 0's per-test bound read on a push run; one follows-row
          rule; `short_of_disk` only once mutants are placed; `scripts/ci_run.py` (run it after every
          `gh pr create` and push, every slice). Its retro (`5.8c-1b-3d-1-retro`): stale worktrees
          swept, Step 0's disk line, `scripts/aws_record.sh` (a whole AWS record in one call).
        - [x] **slice 2** (`5.8c-1b-3d-2`, PR #71, 2026-12-22, ~5.6 h of an 11.6 h estimate; this
          tick lands with its merge): one reader child per container (live: an upload during a
          run's read 5.8 s → 0.06 s); every stored path checked in `read_untrusted`; ENFILE "try
          again"; the switch's owner check and 409/500 split; two record findings (P58-67 again,
          P58-137 new: test child-only code in-process); wcmatch CVE-2026-141598 ignored (review
          2026-12-29). Left: (a) and the three minors with it, below; the root marker file.
          Its retro (`5.8c-1b-3d-2-retro`): six repeats fixed at their input, not their instance:
          the guards and the tests naming a changed doc run first (P58-127); child-only code is
          derived from the calls (P58-126, P58-137 folded in); `up.sh` refuses a worktree
          (PR26-02); `--wall-clock` defaults its base (D1-59); pip-audit's ignores live once in
          `AUDIT_IGNORES`, a passed review day stops the audit (P58-124; all three reviewed
          2026-12-23, none fixed, next 2027-01-06); semgrep left the bar. Next: a prototype passing
          mutmut's `MUTANT_UNDER_TEST` into the reader child, so child code is mutated for real.
          Original entry: 1b-3c's gated follow-ups below; k reader slots after the user's sizing call
          (a child may reach 2.5 GiB, api's `mem_limit` 4608m holds one); `ab()`'s first live caller;
          `sql_connector._ca_file_for`'s `analystai-ca-*.pem` removed at exit (GATED, so it rides
          slice 2's record; retro 1b-3d-1 found 40 left by test runs).
          - K1 (user, 2026-12-22): **one reader child per container**: compose's api and worker
            each `READER_LOCK_PATH=/tmp/reader.lock` (every limit sized with one child each); a
            bare host keeps the shared lock. No per-user wait mechanism beyond `_Turns`'
            round-robin; the residual (N accounts × a 60 s read past another's 120 s wait) stated.
          - Dropped at its plan (debate, user-approved): `read_untrusted`'s `@overload`s (no type
            checker in CI, no plant can fail them); a route scan for "body read first" (the
            watcher's ERROR log says a route that breaks it).
          - Carried from PR #70 (1b-3d-1 retro), not yet done:
            (a) generated per-line plants for `scripts/aws_record.sh` and `scripts/aws_host.sh`
            (P58-136's structural fix: hand-picked plants only cover the last audit's lines),
            before the next AWS record after slice 2;
            (b) the second audit's minors (`docs/proof/1b-3d-1-retro/README.md`): run.sh's `.rc`
            written in place (fixed in slice 2); a TERM waits for the foreground ssh/scp; two
            records from one IP share one ssh rule; a launch cut within seconds may miss the tag
            lookup. The last three go with (a);
            (c) the last check's test gaps (slice 2): the boot-retry test counts no sleeps; the
            cut-launch ssh test doesn't assert terminate and revoke; a fused comment near
            `tests/test_mutation_script.py:1111`;
            (d) pillow CVE-2026-137940 ignored in pip-audit: now in `AUDIT_IGNORES` with its
            review day, which stops the audit when passed (retro 1b-3d-2).
          - Done in `5.8c-1b-3d-2-mutants` (PR #73): `scripts/diff_mutants.py`, every changed
            tooling line mutated, its kills in `docs/mutation/diff_kills.json`, `--check` in CI
            and the hook; CI required by the ruleset "main: CI must pass". Left for its follow-up
            PR: (a) above as a `whole:scripts/aws_record.sh scripts/aws_host.sh` record on AWS
            (ask first); operators it lacks (an assignment's delete, arithmetic, `not`, keyword
            args, decorators); a `.py` tested only by subprocess picked via `doc_readers`; a guard
            that the CI step never gets `continue-on-error`; the local-`main` steps (ci.yml's
            "a local main", `sync.sh`'s, `push_checks.py`'s SETUP entry) and their two tests,
            readerless since `ledger.BASE` is origin/main (removed in its retro, next line).
          - Done in `5.8c-1b-3d-2-mutants-retro` (#73's retro): no local `main` as a base anywhere
            (`push_checks.base_ref` in every base-taking CLI; CI and the AWS host make none; the
            host's base is GitHub's main, fetched at launch); `scripts/ci_run.py <pr> --wait` is
            how CI's end is read.
          - New at its plan: an unmounted uploads volume is recreated empty (compose and an
            upload's `mkdir(parents=True)`), so the root check sees only a root removed while
            running; a marker file at the root would see the rest.
        - [x] slice 3: hash-first refresh with a reader version; REST/`get_json` in the child
          (branch `5.8c-1b-3d-3`, `docs/proof/1b-3d-3/`). A `reader_version` per dataset version,
          restamped in place; an import's unchanged table is known before any read (0.27 → 0.09 s
          a table, live); REST pages parsed in the reader's child, the frame built once. Cut (the
          user, 2026-12-24, "REST only"): vendor `get_json` keeps its in-process separator count:
          fixed hosts, ~150 KB pages, and a child per page would be up to 1,000 queue turns a
          Stripe table (`bounded_json`'s docstring).
        - [ ] slice 4: the briefing as one map; the langgraph bump.
        Already done, still listed below: delete takes the upload lock (94c0d794); the executor's
        `except` narrowed to e2b's errors (19447122). Dropped (user, 2026-12-21, on slice 1's doubt
        review): ledger.py checking a fix's `Readers:` line against `references.py readers`; an
        opt-in line checked against the function that wrote it, unreplayable on history. The
        Readers bullet in CODING_STANDARDS.md names the command instead.
      - From Part 2-tools, for 1b-3d: `_READ_CPU` 30 → 60 s (the user's decision, 2026-12-19, on
        `docs/proof/2-tools/read_cpu.txt`: CI reads the cell-bound workbook in ~16 s, 12-19 past
        30 s; `_READ_WALL` stays 120), with bounds.json's entry's `pending` removed in that commit; ledger.py checks a fix
        commit's `Readers:` line against `references.py readers <field>` (GATED); 1b-3d's live
        proof is `ab()`'s first live caller (`scripts/live_check/ab.py`).
      - From the Part 2-tools retro, for 1b-3d: after `gh pr create`, check that a run exists for
        the head SHA (`gh api repos/<owner>/<repo>/actions/runs?head_sha=<sha>`); none after ~3 min
        → close and reopen the PR (PR #67: GitHub dropped the `opened` event, no CI for ~40 min;
        a first occurrence, no row); `mutation.py`'s 20 GB floor (`short_of_disk`) applies only
        when the run places mutants (a `--lines` run placing none, the stats phase alone, needs one
        copy: 2-tools timed it with a scratch driver).
      - [x] **Part 2-tools retro** (done 2026-12-21, `docs/baselines/phase5_8c.md`): the image
        keyed by uv.lock and the recipe (P58-125), a piped gate or push refused (P58-32), every
        turn carries the clock (D1-59).
      - [x] **Part 2-tools** (done 2026-12-19, `docs/baselines/phase5_8c.md`; ~6 h, before 1b-3d's record; from 1b-3c's root-cause audit: 44 of 125
        fix commits since 2026-12-04 fixed the gates, not the product). First (1b-3c retro: the
        largest time sink, ~7 h of its 17.1 h in three records): `caller_tests` narrowed to the
        module that defines a function, as below. Also from the retro: the 2026-12-19 nightly
        (run 50492010728, at 03c14a9) failed `test_a_workbook_at_its_cell_bound_reads_inside_the_readers_limits`
        with "read time": a 2 M-cell workbook (measured 8 s CPU alone) passed the reader's 30 s
        `RLIMIT_CPU` on 12-17 and 12-18 but not 12-19, so a user's workbook at the cell bound can be
        refused on a slow host. Measure its CPU on the CI runner, then set the bound with the
        bounds item below (csv_connector.py is GATED: the user's word, and 1b-3d's record). Then:
        mutmut's copy derived from
        `git ls-files` so `also_copy` is deleted (P58-67 ×5, P58-81 ×5: a hand list fixed one
        environment at a time); the remaining hand lists derived from their source of truth
        (`SOURCE_GUARDS`; readers by an AST scan of attribute and key access, D1-38); bounds in
        tests and compose named by a measurement file, with 2× headroom checked against CI's
        recorded durations (P58-107, P58-55); a live A/B number printed only beside its A/A control;
        `caller_tests` matching a bare name (`check` pulled 111 test files into 1b-3c's audit
        record, ~70 min of stats each) narrowed to the module that defines it.
      The items as carried, with their reasons:
      - stated limits, revisit on a recurrence: a new assert with side effects is free (a position
        rule still frees a trailing one, a "calls anything" rule flags nearly every assert); a
        changed `.ts` test or e2e helper reports "expected value changed" whatever changed (so a
        test that only grows asks a reason too); the rate never sees a squash or rebase merge (no
        merge commit) and the hook fetches `origin` whichever remote is pushed to; the gate's own files (evidence.py, ci.yml) can be edited by
        the PR they check — CI's `pull_request` workflow is the PR's copy and CODEOWNERS enforces
        nothing solo, so the user's merge approval is the control (user, 2026-12-12: no
        `pull_request_target` exception); revisit if agents ever merge unattended;
      - the REST API source and `imports.get_json` read in the child (the brief's 1b-2 item 4, moved
        at the plan debate: a child returning the parsed object by pickle rebuilds it whole in the
        parent, U22's ~957 MB, so the move as planned protected nothing). The child must return a
        bounded frame chunk and the next cursor, with the values budget kept in the child;
        `bounded_json(count_separators=True)` stays until then;
      - P58-55 (still open): import refreshes per process are unbounded; their reads now take the
        gate and count toward the bytes, but the number of refreshes needs its cap;
      - the per-IP ceilings behind a proxy (1b-2's automated security review): uvicorn reads the
        client from `X-Forwarded-For` only from `FORWARDED_ALLOW_IPS` (README says to set it); a test
        that two clients behind a trusted proxy get separate buckets;
      - k reader slots a host (k lock files) and a per-user share of the wait (now 1b-3d's): with
        one reader, a few accounts uploading files built to take 30 s each can push others past the
        2-minute wait (1b-2 security review; per-IP ceilings and the request-only count narrow it);
      - the briefing as one map of column records, then reconsider the 2 Mi name bound;
      - a reader version per dataset version;
      - delete takes the upload lock (done: 94c0d794, 1b-3b-1);
      - imports' hash-first refresh;
      - narrow the executor's broad `except` to e2b's errors (done: 19447122, 1b-3b-1);
      - langgraph ≥ 1.2.25's resume break (pinned at 1.2.5);
      - r2b's 3 remaining minors (ExceptionGroup in `_said`, the guard's relative and star imports,
        `nested_pytest_env`'s `LC_ALL`).
    - [x] **1b-2 as first written** (kept for its list): the read gate as one child per host (an `flock` in
      `session_data_dir`), fair across users, and the queue of reads holding their bytes bounded (U7/U8);
      per-user rate limits; the REST API source and `imports.get_json` read in the child; the README's host
      size back to 4–6 GB once the gate lands; imports' refresh hash-first ("equal to latest"); the briefing
      event as one map of column records (it repeats each name ~7 times: 57 MiB with emoji names at the
      bound), then reconsider the 2 Mi name bound; a reader version per dataset version (a re-upload of bytes
      stored before a reader rule changed isn't read again); delete takes the upload lock; the executor's
      broad `except` narrowed to e2b's own errors; langgraph ≥ 1.2.25's resume break (pinned at 1.2.5);
      1a-r2a's minors (refusal words for "read interrupted", Sheets and "too large", RLIMIT_FSIZE in the clamp
      warning, ENOSPC, soft = hard CPU) and r2b's (ExceptionGroup in `_said`, relative and star imports in
      the guard, `nested_pytest_env`'s `LC_ALL`; `format_exception` near the memory limit fixed in 1b-1 by CI).
    - [x] **1b** (split 1b-1 / 1b-2 at its plan) gained, from 1a-r2b: **P58-86** (closed in 1b-1): the sandbox's stdout bounded at the stream
      (e2b `on_stdout`, a byte budget said in words), the guaranteed briefing bounded at its source with
      its must-pass case (the widest frame the reader admits: 2.98 MiB at 10,000 columns today), and the
      column-name bound in the shared load path (a 5 MB CSV header name is admitted); r2b's minors
      (baseline → Part 6c-fixes-1a-r2b → Minors). From 1a-r2a: the REST API source and `imports.get_json` read in the child (they
      keep `bounded_json(count_separators=True)` with `[` counted meanwhile); the read gate as one child
      per host (an `flock` in `session_data_dir`), fair across users; reads queued in a process hold their
      bytes (U7/U8): bound the queue; the README's host size back to 4–6 GB once the gate lands; the
      re-review's minors (baseline → "Part 6c-fixes-1a round 2" → Minors): refusal words for "read
      interrupted", Sheets and "too large", RLIMIT_FSIZE in the clamp warning, ENOSPC, soft = hard CPU.
      pip-audit flags urllib3 2.7.0 and wcmatch 10.1 on main: a dependency bump, its own small PR.
- [ ] **6d (optional, the user decides at 6c's end)**: the earlier sources, retested only (oracle, matrix,
  one k=1 each): share links, Postgres, MySQL, MariaDB, SQL Server, SQLite, REST API, Sheets.

Then: the user signs off → Phase 5.8d.
