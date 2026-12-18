# Part 6c-fixes-1b-3c: proof (2026-12-18, branch `5.8c-1b-3c`, the Mac + colima + AWS)

The reader child's minors: ExceptionGroups said by their cause, a read dropped when its caller
left, stored uploads opened in the child, the upload's shape check without the frame, the child
first in the OOM killer's line, and the parser guard and the nested-pytest environment. Each item's
test was red at its commit and green after ([red.txt](red.txt)); 19 plants, every one caught
([plants.txt](plants.txt)); the live runs in [live.txt](live.txt), from [harness/](harness/) (kept as `.py.txt`, as earlier Parts' are: records, never product code
the reader guards read).

## Claims

| # | claim | artifact | reproduce | result |
|---|---|---|---|---|
| I1 | a MemoryError inside an ExceptionGroup (nested, or as a group's context) is said as memory, not our bug | red.txt I1; plants p1 | `pytest tests/test_read_child.py -k says_an_end` | red at 7dc7d933, green at b652894c |
| I3 | a stored upload is opened in the child (O_NOFOLLOW), never read in the API (both callers pass the Path: plants p16, p17); a missing one is refused before it queues; a link is refused in words; any other OSError stays a bug | red.txt I3/I4; plants p3, p4, p7, p8 | `pytest tests/test_read_child.py tests/test_read_queue.py` | P3 below: worker +304 MiB (main) → +21 MiB (branch) |
| I4 | the upload's shape check gets (columns, rows) from the child: the frame never enters the API, and a frame past the cap is still refused | red.txt I3/I4; plants p5, p6 | `harness/shape_peak.py.txt <checkout> <file>` (run as a .py) | P2c below: `_shape` +220 → +44 MiB, +244 → +95 MiB |
| I5 | a request whose client disconnected stops waiting and reading: "file read dropped: its caller left", nothing stored | red.txt I5; plants p9–p12 | `harness/proof.py.txt` (P1) | P1 below: main stored the abandoned upload, the branch dropped it |
| I2 | the reader child is the OOM killer's first pick (oom_score_adj 1000) | red.txt I2 (Linux); plants p2 by hand | `harness/p4.py.txt` in the Linux image; `scripts/linux_tests.sh tests/test_read_child.py` | P4 below: child 0/748 (main) → 1000/1415 (branch); the API 0/~697 both |
| I6 | the parser guard reads relative imports and refuses star imports | red.txt I6; plants p12a–d, p13, p14 | `pytest tests/test_reader_guards.py` | green; domain_pack's relative imports now read |
| I7 | `nested_pytest_env` keeps LC_ALL and SSL_CERT_FILE | red.txt I7; plants p15 | `pytest tests/test_perf.py -k nested` | green |
| G | the gate: every changed gated function at its mutation score | `docs/mutation/gate.json` (the AWS record) | `uv run python scripts/mutation.py --check main` | PENDING: the record runs on AWS (29a0932b); its gate.json lands before the PR |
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
| P3 a run's read waiting 20 s on the held lock: the worker's RSS | 87 → 391 MiB (+304) | 284 → 305 MiB (+21) |
| P2c `_shape` in a fresh process, the kernel's peak (ru_maxrss): 44 MiB of one-digit ints (2.3M × 10) | +220 MiB | +44 MiB |
| P2c the same, the 95 MiB CSV (2.4M × 5) | +244 MiB | +95 MiB (the bytes' pickled copy to the child) |
| P2b, P2 the API's whole upload, `ps` every 50 ms: ints / 95 MiB | +91 / +234 MiB | +90 / +192 MiB |
| P4 colima, a read in progress: oom_score_adj / oom_score | API 0 / 697, child 0 / 748 | API 0 / 696, child **1000 / 1415** |

P2b and P2 don't separate main from the branch: main holds the frame for the tens of milliseconds
between unpickling and taking its length, between `ps` samples, and the request's peak is the body
plus its pickled copy. P2c, in-process by the kernel's own count, is I4's measure.

P4 is what an operator acts on. On main the child and the API score within 51 points of each other,
so in a cgroup OOM the kernel may take the API, with every waiting request. On the branch the
child is ahead by more than 700.

## Mutation

The record (AWS m6a.2xlarge) runs `scripts/mutation.py _said _missing_upload _bytes_of _shape_of
_read_in_child read_untrusted _watch _read_gated CSVConnector._read --lines main --record`. The
first try, on cf881c16, stopped in its preflight within minutes: two test_read_gate tests read
`.gitignore`, `.dockerignore` and frontend's files, which mutmut's copy lacked (row R; the Mac
preflight in mutmut's copy then found that mutmut never makes a nested file's folder, fixed in
29a0932b before the second try).

The narrow Mac run (tests read_child, read_queue, read_minors) before the record: every function
1.0 but `_bytes_of`, 25/26: the survivor `O_RDONLY & O_CLOEXEC` was equivalent (PEP 446: `os.open`
is close-on-exec already), so the flag was removed (cf881c16).

## Reviews

| stage | reviewer | majors | minors | outcome |
|---|---|---|---|---|
| S5 gated | code-review (high), silent-failure-hunter | 4 | several | fixed red-first before the record (798c1faa, b7ca6674): server faults stay bugs, the missing-upload log line, `expired()`, the watcher reads one message and its exception is retrieved, the stored-upload test spies on `io.open` |
| S5 debate round 3 | red team vs advocate on the two reversals | 0 | 3 | both KEEP; residuals: chat's path check (follows.md), ENFILE/ESTALE as retryable (ledger), the uid in a log line (accepted: opaque, the scrubber masks PII) |
| S9 | code-review (standards + spec) | 1 blocker, 2 major | 0 | the blocker: the harness as tracked `.py` turned test_reader_guards red (fixed: `.py.txt`, 8c19258d); the majors: "k reader slots" not said as moved and row G's record not landed (both said above; G lands before the PR) |
| S9 | silent-failure-hunter | the same blocker | 2 | the oom write's OSError passes silently on a Linux with a read-only /proc (follow-up: gated code, a record each); the also_copy guard's regex skips f-strings and a third path part (named in its docstring) |
| S9 | pr-test-analyzer | 1 | 4 | the major: no test saw either caller go back to reading bytes (new test 5a501ea5, plants p16/p17 caught); minors: the cap test's shape case runs the same code where FSIZE holds (the in-process `_shape_of` test is its check), no disconnect through the whole app stack (the middleware and the watcher are each tested; follow-up), the purged switch's log without a traceback, five awaits bounded by the reader's 120 s, not 10 s |
| S9 | security review | 0 high, 0 medium | 2 low + 1 note | the lows are round 3's residuals (the uid in the missing-upload log line; chat's path check, follows.md); the note: a future route that reads a file before its body would lose a body chunk to the watcher (logged, the pipelining limit; no route does today) |
| S9 | type-design-analyzer | 0 | 4 | follow-ups (gated code: each would cost a record): overloads on `shape`, the path check in `read_untrusted`, `_shape_of`'s kind, the ContextVar's type |
