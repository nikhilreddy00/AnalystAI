# Part 6c-fixes-1b-3c: proof (2026-12-18, branch `5.8c-1b-3c`, the Mac + colima + AWS)

The reader child's minors: ExceptionGroups said by their cause, a read dropped when its caller
left, stored uploads opened in the child, the upload's shape check without the frame, the child
first in the OOM killer's line, and the parser guard and the nested-pytest environment. Each item's
test was red at its commit and green after ([red.txt](red.txt)); 19 of 19 automated plants caught, plus p2 by hand in the Linux image
([plants.txt](plants.txt)); 6 blind holdout plants, 6 caught after one new test (S12 below); the live runs in [live.txt](live.txt), from [harness/](harness/) (kept as `.py.txt`, as earlier Parts' are: records, never product code
the reader guards read).

## Claims

| # | claim | artifact | reproduce | result |
|---|---|---|---|---|
| I1 | a MemoryError inside an ExceptionGroup (nested, or as a group's context) is said as memory, not our bug | red.txt I1; plants p1 | `pytest tests/test_read_child.py -k says_an_end` | red at 7dc7d933, green at b652894c |
| I3 | a stored upload is opened in the child (O_NOFOLLOW), never read in the API (both callers pass the Path: plants p16, p17); a missing one is refused before it queues; a link is refused in words; any other OSError stays a bug | red.txt I3/I4; plants p3, p4, p7, p8 | `pytest tests/test_read_child.py tests/test_read_queue.py` the tests and plants (P3 below is withdrawn: RSS can't separate main from the branch) |
| I4 | the upload's shape check gets (columns, rows) from the child: the frame never enters the API, and a frame past the cap is still refused | red.txt I3/I4; plants p5, p6 | `harness/shape_peak.py.txt <checkout> <file>` (run as a .py) | P2c below: `_shape` +220 → +44 MiB, +244 → +95 MiB |
| I5 | a request whose client disconnected stops waiting and reading: "file read dropped: its caller left", nothing stored | red.txt I5; plants p9–p12 | `harness/proof.py.txt` (P1) | P1 below: main stored the abandoned upload, the branch dropped it |
| I2 | the reader child is the OOM killer's first pick (oom_score_adj 1000) | red.txt I2 (Linux); plants p2 by hand | `harness/p4.py.txt` in the Linux image; `scripts/linux_tests.sh tests/test_read_child.py` | P4 below: child 0/748 (main) → 1000/1415 (branch); the API 0/~697 both |
| I6 | the parser guard reads relative imports and refuses star imports | red.txt I6; plants p12a–d, p13, p14 | `pytest tests/test_reader_guards.py` | green; domain_pack's relative imports now read |
| I7 | `nested_pytest_env` keeps LC_ALL and SSL_CERT_FILE | red.txt I7; plants p15 | `pytest tests/test_perf.py -k nested` | green |
| G | the gate: every changed gated function at its mutation score | `docs/mutation/gate.json` (the AWS record) | `uv run python scripts/mutation.py --check main` | the record at 29a0932b (AWS, 53 test files): 9 functions, every one 1.0, 160 killed, 0 survivors, 0 timeouts; `--check main` exit 0 |
| R | mutmut's copy holds every tracked file a test names (P58-67's class, fifth time) | d48589da red, 07766b45/29a0932b green | `pytest tests/test_mutation_script.py -k every_repo_file` | red on test_read_gate's 4 paths, then green; the Mac preflight in mutmut's copy green |

**Not in this Part.** "k reader slots", in the handoff's 1b-3c line, moved to 1b-3d by the
user's decision (2026-12-18): it pays its own record there anyway.

**Stated limits.**
- Behind a proxy, a disconnect reaches the API only when the proxy closes its upstream connection.
- With HTTP/1.1 pipelining the watcher hears the next request, not a disconnect: it stops
  listening (logged), and the normal bounds apply.
- An access log counts "caller left" as a 503.
- O_NOFOLLOW refuses a link in the last part of the path only. The rest is the caller's path check:
  `CSVConnector` checks the path; chat's switch reads a path that was owner-checked when stored
  (a follow-up puts the check in `read_untrusted`: docs/follows.md).
- On macOS (no RLIMIT_FSIZE), a shape read's dump past the cap is caught by `_shape_of`'s own size
  check, not the kernel.

## The live runs ([live.txt](live.txt))

main = 03c14a9c in a detached worktree, the branch = 29a0932b; `scripts/live_check` stacks
(production mode, asyncpg, API + worker, dummy model keys: $0), each started fresh before its run.
Every upload carries fresh bytes: the route answers bytes the user already has from the store
without reading them, and both stacks share one Postgres. (The first runs missed that and measured
nothing; they are not quoted.)

| probe | main | branch |
|---|---|---|
| P1 an upload abandoned (curl --max-time 5) while the host lock is held | no log line; stored once the lock was released (its sha256 found) | "file read dropped: its caller left"; never stored |
| P3 a run's read waiting 20 s on the held lock: the worker's RSS (**withdrawn**, below) | 87 → 391 MiB (+304) cold; warm: 1315 → 1315 (+0) | 284 → 305 MiB (+21) |
| P2c `_shape` in a fresh process, the kernel's peak (ru_maxrss): 44 MiB of one-digit ints (2.3M × 10) | +220 MiB | +44 MiB |
| P2c the same, the 95 MiB CSV (2.4M × 5) | +244 MiB | +95 MiB (the bytes' pickled copy to the child) |
| P2b, P2 the API's whole upload, `ps` every 50 ms: ints / 95 MiB | +91 / +234 MiB | +90 / +192 MiB |
| P4 colima, a read in progress: oom_score_adj / oom_score | API 0 / 697, child 0 / 748 | API 0 / 696, child **1000 / 1415** |

P2b and P2 don't separate main from the branch: main holds the frame for the tens of milliseconds
between unpickling and taking its length, between `ps` samples, and the request's peak is the body
plus its pickled copy. P2c, in-process by the kernel's own count, is I4's measure.

P3 is withdrawn (post-green audit). Main's +304 was a cold worker (its first run loads the
libraries and graph) against a warm branch worker. Rerun with a warm-up run first, main shows +0:
the warm-up's high-water RSS hides the 95 MiB read. A worker's RSS can't tell main from the branch,
so I3 rests on its tests and plants (p3, p16, p17: the parent never reads a stored upload).

P4 is what an operator acts on. On main the child already scores above the API, but only by 51
points: the API's memory growing past the child's (every waiting request) puts the API first. On
the branch the
child is ahead by more than 700.

## Mutation

The record (AWS m6a.2xlarge) runs `scripts/mutation.py _said _missing_upload _bytes_of _shape_of
_read_in_child read_untrusted _watch _read_gated CSVConnector._read --lines main --record`. The
first try, on cf881c16, stopped in its preflight within minutes: two test_read_gate tests read
`.gitignore`, `.dockerignore` and frontend's files, which mutmut's copy lacked (row R; the Mac
preflight in mutmut's copy then found that mutmut never makes a nested file's folder, fixed in
29a0932b before the second try). The second try, on 29a0932b, its log read at +10 min:

| function | score | killed |
|---|---|---|
| `_said` | 1.0 | 4 |
| `_missing_upload` | 1.0 | 12 |
| `_bytes_of` | 1.0 | 25 |
| `_shape_of` | 1.0 | 5 |
| `_read_in_child` | 1.0 | 6 |
| `read_untrusted` | 1.0 | 57 |
| `_watch` | 1.0 | 21 |
| `_read_gated` | 1.0 | 22 |
| `CSVConnector._read` | 1.0 | 8 |

0 survivors, 0 timeouts, 0 without tests; `docs/mutation/gate.json` is the host's file byte for byte.
`_child` (and its oom_score_adj write) is `@_runs_in_child`: mutmut skips it, its tests are its check
(I2 by hand in the Linux image).

The narrow Mac run (tests read_child, read_queue, read_minors) before the record: every function
1.0 but `_bytes_of`, 25/26: the survivor `O_RDONLY & O_CLOEXEC` was equivalent (PEP 446: `os.open`
is close-on-exec already), so the flag was removed (cf881c16).

## Tests changed

- `tests/test_evidence_history.py::test_merged_prs_the_rule_was_not_written_from_are_red` (check changed): PR #46 changed `_child` with no plant, and the plant guard now says so on that real history. The "no proof" line moves from `got[-2]` to `got[-3]`, the guard's finding is asserted at `got[-2]`, and "no follows row" stays last. Every earlier assert is kept.
- `tests/conftest.py::<module>` (module changed): `_NESTED_KEEP` adds `LC_ALL` and `SSL_CERT_FILE` (I7). Nothing is removed; every other name the allow list held is still kept.
- `tests/test_one_definition.py::<module>` (module changed): in `_NOT_PAGING`, the entry for `read_untrusted` moves to `_read_gated`, the function that now holds the repeated-cancel wait (I5 split the read in two). `_watch` is added with its reason: it reads the request's channel until the client leaves, and is cancelled when the read ends. No entry is dropped without its function moving.
- `tests/test_perf.py::test_a_nested_pytest_gets_only_the_allowed_environment` (check changed): the expected allow list gains `LC_ALL` and `SSL_CERT_FILE`, exactly the two names I7 adds. The disallowed names (CI_SHARD, xdist's) are still asserted absent, and `test_a_nested_pytest_keeps_the_locale_and_the_certificates` is new.
- `tests/test_read_child.py::test_a_result_past_its_cap_is_never_written_whole` (check changed): the read now passes `shape=shape`; with `shape=False` it is the same check as before. With `shape=True` it adds the shape read's own case (the frame is dumped first, so a frame past the cap is still refused). The asserts are unchanged.
- `tests/test_read_child.py::test_a_result_past_its_cap_is_never_written_whole` (decorator changed): `@pytest.mark.parametrize("shape", [False, True])`, as above. The `False` case is the old test; nothing is skipped or marked xfail.
- `tests/test_read_child.py::test_how_the_child_says_an_end_in_process` (body changed): only added, 4 asserts for I1 (a group holding a MemoryError, a nested group, a group as `__context__`, a group without one still a bug). No existing assert changed.
- `tests/test_read_queue.py::<module>` (module skip): the new `_Client` class has an `__init__`. It is the fake ASGI client the I5 tests drive (one body chunk, then a wait or a disconnect), not a test class: pytest never collected it, and nothing is skipped.
- `tests/test_reader_guards.py::<module>` (module changed): `import importlib.util`, for `_from_module`'s `resolve_name` (I6).
- `tests/test_reader_guards.py::_parser_calls` (body changed): a relative import is now resolved to its module through `_from_module` (it was skipped), and a star import is a finding. Stronger: the guard reads imports it used to skip (I6; plants p12a–d, p13, p14).
- `tests/test_reader_guards.py::_unjudged_modules` (body changed): the same resolution through `_from_module`, so a relative import's module is judged too.
- `tests/test_evidence.py::<module>` (module changed): the module constant `CHILD`, a source with one `@_runs_in_child` function, for the new test of the child-code plant guard (pre-merge audit). No existing statement changed.
- `tests/test_push_checks.py::<module>` (module changed): the module constant `TREE_GUARDS` and the helper `_always_run`, for the new test that the hook checks its ports first and always runs the tree guards (pre-merge audit). No existing statement changed.

## Reviews

| stage | reviewer | majors | minors | outcome |
|---|---|---|---|---|
| S5 gated | code-review (high), silent-failure-hunter | 4 | several | fixed red-first before the record (798c1faa, b7ca6674): server faults stay bugs, the missing-upload log line, `expired()`, the watcher reads one message and its exception is retrieved, the stored-upload test spies on `io.open` |
| S5 debate round 3 | red team vs advocate on the two reversals | 0 | 3 | both KEEP; residuals: chat's path check (follows.md), ENFILE/ESTALE as retryable (1b-3d, the handoff), the uid in a log line (accepted: opaque, the scrubber masks PII) |
| S9 | code-review (standards + spec) | 1 blocker, 2 major | 0 | the blocker: the harness as tracked `.py` turned test_reader_guards red (fixed: `.py.txt`, 8c19258d); the majors: "k reader slots" not said as moved and row G's record not landed (both said above; G lands before the PR) |
| S9 | silent-failure-hunter | the same blocker | 2 | the oom write's OSError passes silently on a Linux with a read-only /proc (follow-up: gated code, a record each); the also_copy guard's regex skips f-strings and a third path part (named in its docstring) |
| S9 | pr-test-analyzer | 1 | 4 | the major: no test saw either caller go back to reading bytes (new test 5a501ea5, plants p16/p17 caught); minors: the cap test's shape case runs the same code where FSIZE holds (the in-process `_shape_of` test is its check), no disconnect through the whole app stack (the middleware and the watcher are each tested; follow-up), the purged switch's log without a traceback, five awaits bounded by the reader's 120 s, not 10 s |
| S9 | security review | 0 high, 0 medium | 2 low + 1 note | the lows are round 3's residuals (the uid in the missing-upload log line; chat's path check, follows.md); the note: a future route that reads a file before its body would lose a body chunk to the watcher (logged, the pipelining limit; no route does today) |
| S9 | type-design-analyzer | 0 | 4 | follow-ups (gated code: each would cost a record): overloads on `shape`, the path check in `read_untrusted`, `_shape_of`'s kind, the ContextVar's type |

## S12 post-green proof audit

**Fresh auditor** (no build context; given only the PR body, this folder, the diff and the handoff
entry; brief: disprove). Verdict: "I could not disprove any claim." Re-ran: the touched tests (303
passed, 5 skipped), `--check main` (exit 0), `--plants plants.py` (19 of 19), `evidence HEAD`
(exit 0); no product code changed after 29a0932b, the commit the live runs and the record used.

| finding | severity | outcome |
|---|---|---|
| P3's +304 → +21 compared a cold main worker with a warm branch worker | major | rerun warm: main +0, so RSS can't separate them; P3 withdrawn, I3 rests on its tests and plants |
| P4's words: on main the child already scored above the API | minor | reworded: the change widens a 51-point lead to over 700 |
| "19 plants" counted p2, which runs by hand | minor | "19 of 19 automated, plus p2 by hand" |
| P58-125's retry has never built a real image (the run used the old image, retagged) | minor | said in P58-125 and the PR; it runs at the next `uv.lock` change |

**Blind holdout**: a second agent, which never saw `tests/` or the plant list, wrote 6 plants
from the product diff alone (sha256 `6d6dcdd3…cc438`;
[harness/holdout_plants.py.txt](harness/holdout_plants.py.txt)), run with the touched test files:

| plant | first run | after |
|---|---|---|
| `_said` skips a group's members | CAUGHT | CAUGHT |
| `_bytes_of` follows symlinks | CAUGHT | CAUGHT |
| the child shapes a refusal too (`if shape:` without `out[0] == "ok"`) | **MISSED** | CAUGHT: new test da3995eb (a refused file says the same words on a shape read) |
| `_watch` never ends the read | CAUGHT | CAUGHT |
| the middleware leaks `receive` | CAUGHT | CAUGHT |
| chat passes the path as a str | CAUGHT | CAUGHT |

The missed plant: the mutation record's survivors were 0 because `_child` is `@_runs_in_child`, so
mutmut never mutates it; only plants reach it. The new test passed on the branch at its commit and
fails under the plant (`RuntimeError: file reader ended (1) without a result`).

## Pre-merge audit (the user's, after S12)

Six reviewers ran in parallel, each given the code and not my conclusions: correctness,
silent-failure, test gaps, security, unfinished work, and the root cause across 6c. Correctness and
security found nothing at major or above. Ranked, with what was done:

| # | sev | finding | done | proof |
|---|---|---|---|---|
| 1 | major | the "never read in the API" spy patched `io.open`; `open()` doesn't go through it (checked in 3.11) | `builtins.open` patched too | p18 CAUGHT |
| 2 | major | the child's own `_bytes_of` was never reached through a real child (the parent's `is_file` stopped every missing case) | a link through `read_untrusted`; an upload purged while its read waits | p19 CAUGHT by both |
| 3 | major | child code had no automatic check (mutmut skips `@_runs_in_child`: the S12 miss) | `evidence` asks a changed child function for a plant inside it, and a plant list for a run newer than what it names | test red (395d27d6), then green; on this branch it passes on p6 |
| 4 | major | the plan's F6 doubt verdicts and F5 weakened-bar report were never done | F5 below; F6 in the second review | below |
| 5 | medium | the mid-read kill test slept 1 s, so on a cold forkserver it could test the pre-start kill | it waits until its child was started | p21 CAUGHT |
| 6 | medium | five new reads in tests were bounded only by the reader's 120 s | `wait_for` 30–60 s | — |
| 7 | medium | `source.absolute()` untested | measured equivalent: a forkserver child starts in its parent's directory; no test, the line goes to 1b-3d | [harness/forkserver_cwd.py.txt](harness/forkserver_cwd.py.txt): child cwd `/private/tmp` after the parent's chdir |
| 8 | minor | docs: plant count, "ENFILE (ledger)", stale carried items, the Key File Map | fixed | this commit |
| 9 | process | the pre-push port check came last (a 15-minute run lost); tree guards ran only via importers (the harness blocker) | ports right after `evidence`; the guards always run (+16 s) | hook test red on the old hook, green on the new; with :3100 held, the hook stops in 2 s; P58-127 |

Cut at the plan debate: a queue-wait test with `receive` set (no plant fails only it: `_gate` says
its own timeout) and a whole-stack ASGI disconnect test (its plant is p11, already caught). Both
are in 1b-3d. Deferred to 1b-3d because each is gated text, a record apiece: the unmounted volume
said as "missing upload", the oom write silent on a read-only /proc, the watcher's non-disconnect
at ERROR, the path in an INFO log, and chat's pre-existing 409 for our bug.

**F5, the weakened bar** (constraint-driven-development; `evidence HEAD` exit 0 plus a grep of the
diff outside docs):
- 0 removed asserts.
- 0 xfail, 0 `pytest.skip`, 0 `type: ignore`, 0 `pragma: no mutate`.
- 1 `skipif`: the oom test, Linux only. It runs in the Linux image (`red.txt` I2) and in CI.
- 2 new `noqa`:
  - BLE001 in `_watch`: a `receive` that raises is logged and the read goes on (plant p12a);
  - E731 in a guard test's lambda.
- The child's BLE001 was already on main.

**Root cause of the repeats** (the 6c ledger and Part notes, counted): G (tooling) holds 56 rows and
43 recurrences, and 44 of the 125 fix commits since 2026-12-04 fixed the gates, not the product.
The five classes:
1. checks written in one environment that fail in another;
2. hand lists instead of derived ones;
3. proof that passes for the wrong reason;
4. checks that run late;
5. bounds guessed on one machine.

This audit built the fixes for 3 (P58-126) and 4 (P58-127). The fixes for 1, 2 and 5 are "Part
2-tools" in the handoff, ~6 h, ranked by recurrences prevented per hour.

### The second review (the audit's own diff, `78f3e7f6..HEAD`)

Two reviewers ran in parallel, given the code only: code-review (with F6's three doubts) and
pr-test-analyzer. Then a second blind holdout aimed at this diff.

| finding | sev | done | proof |
|---|---|---|---|
| a `plants.py` that doesn't parse, isn't a literal, or has a row whose tests aren't a list crashed `evidence` with a traceback | important | a finding names the file and why | 3 parametrized cases, red (49b6cbaa) then green |
| a renamed file read every child function as changed | important | the guard reads `changes()`' old path | the moved-and-commented case |
| `PLANTS: list = [...]`, and `@module._runs_in_child`, unread | minor | both read | their cases |
| the plant checks ran only when product code changed | minor | they run on every branch | the unreadable-list cases (no product change) |
| the purge test slept 0.5 s and left its read behind on a red run | minor | it polls, and ends its read on failure | — |
| "an old Part's merged list counts" (test analyzer, rank 1) | — | not a bug: `present` is the branch's changed files; `evidence HEAD` exit 0, and only this Part's list is in the diff | `git diff --name-only` |
| `old` inside the function's text accepts a comment's words; a decorated method isn't read | minor | stated in the docstring (`ponytail:`) | — |

**F6, the three doubts** (doubt-driven-development, a fresh reviewer given the code):
- **(a) The watcher's cancel semantics: holds.** A cancel can't leak the child or the gate. A read
  that finishes just as its client leaves is said as "caller left"; the client is gone, so no one
  hears it (already stated).
- **(b) Dump, then rewrite: holds.** `f.tell()` inside the open file counts the buffered bytes. A
  child killed between the truncate and the rewrite has a negative exit code, so its file is never
  unpickled.
- **(c) A Path counting 0 bytes: holds.** The byte budget bounds the API's memory, and a waiting
  Path holds none; the read count and per-user caps still bound the queue.

**Second blind holdout** (6 plants on `evidence.py` and the hook, written without `tests/`;
sha256 `d2fce9cb…a420`; [harness/holdout2_plants.py.txt](harness/holdout2_plants.py.txt)):
- **First run: 0 of 6.** Each plant runs in a fresh worktree of HEAD, and I committed the red cases
  mid-run, so the tests were red without any plant. A slip of mine, not a result.
- **Then 4 of 6.** h3 (a list never run on the branch passed as current) and h5 (a port dropped
  from the hook's check) were MISSED.
- **After the two tests (7beebfaa): 6 of 6.**
- A pre-existing test fails only in the plant runner's stripped environment, on main too:
  `tests/test_push_checks.py::test_the_nightlys_own_path_bare_given_under_deep_is_bounded`. Its
  plants therefore name the guard's tests (1b-3d, the handoff).

**The guard's mutation record** (Mac, $0; the plan had wrongly said no gated function changed):
- **Record 1 died 69 min into stats.** I committed while it ran, so its detached copy was no longer
  at the branch's tip, and `part_commits` then found "no commits of" the branch: P58-67's
  recurrence. Fix, red first (26e8b31b → fb6954bf): a detached checkout on the branch's line is
  that branch's work.
- **Record 2: 30 survivors.** `_plant_rows` had 7, `_plants` 20, `part_commits` 3. Each became a
  case in `tests/test_evidence.py` (d52b48cc). Two git calls became simpler forms: one
  `branch --contains`, and `rev-list` in place of `log --format=%H`. Before the re-record, the 17
  distinct survivors were run as plants against the new tests: **17 of 17 caught**.
- **Record 3 (28bcd274):** `_plant_rows` 42 killed, `_child_defs` 21, `_plants` 146, `check` 8,
  `part_commits` 16 plus 2 named equivalents: **0 survivors**. `--check main` exit 0.
- **The guard at work on this branch:** `evidence HEAD` refused "stale plants: plants.txt last
  changed before tests/test_read_queue.py". The purge test began polling after the last plant run,
  a gap I had missed. Rerun at 26eb9915: 22 of 22.
