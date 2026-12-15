# Part 6c-fixes-1b-3b-2-3b: proof (2026-12-15, branch `5.8c-1b-3b-2-3b`, colima + the Mac, $0)

The API's memory limit, `MAX_REFRESHES` and `TABLE_BYTES` are sized together from the host and
measured in colima. An API that starts ends the refreshes a dead process left. The tests were red
at each test commit and green after: [red.txt](red.txt). There are 16 plants, each caught for the
reason it names: [plants.txt](plants.txt). The harness is
[harness/stack.txt](harness/stack.txt), [harness/drive.py.txt](harness/drive.py.txt),
[harness/ratios.py.txt](harness/ratios.py.txt) and [harness/kill.py.txt](harness/kill.py.txt);
the 1b-3b-2-2 harness was reused and extended.

"The host" is the colima VM: 8 GiB for the measurements, then 7 GiB (6,916 MiB seen by the
kernel) for the live proofs, with 4 CPUs, aarch64, kernel 6.8 and no swap. The production image
ran with `APP_ENV=production`.

## 1. What the API holds (colima, the held bytes: anon + shmem + kernel + sock, sampled every 0.25 s)

From [rss.txt](rss.txt), with a fresh container for each scenario:

| scenario | held max | over idle |
|---|---|---|
| idle (reader forkserver included) | 397 MiB | — |
| 8 users × a 95 MB csv at once | 2,721 MiB | **+2,326** (`UPLOAD_PEAK`) |
| a 92 MB distinct jsonl + 7 csv queued | 2,587 MiB | +2,192 |
| 1 Stripe refresh at ROW_CAP, recorded | 687 MiB | +291 |
| 1, padded (Stripe's metadata maximum) | 730 MiB | +332 |
| 4 at once, padded, all holding their first table | 1,490 MiB | +1,094 (+274 each) |

What a table costs once built, measured on the Mac (`sys.getsizeof`-based, the same on any 64-bit
CPython), is in [ratios.txt](ratios.txt). The frame is ×0.19 of the held rows. The parquet buffer
plus its copy is ×0.28, measured incompressible. The largest held row is 2,274 B, and Stripe
invoices at ROW_CAP hold 191 MiB.

## 2. The sizing (api/routes/imports.py, its comment has the math)

The API's limit is the host (7 GiB) less 1 GiB for the rest of the stack, less Postgres's
1,536 MiB, which gives **4,608 MiB**. Of that, 4,608 / 1.2 = 3,840 MiB is usable. Taking away the
idle process (397) and the upload peak (2,326) leaves 1,117 MiB for refreshes. Split two ways,
each refresh gets 558 MiB, so **`MAX_REFRESHES = 2`**. `TABLE_BYTES` is then (558 − 112) / 1.47
= 303 MiB, rounded down to 16 MiB, which gives **288 MiB**. That is above the floors of 271 MiB
(ROW_CAP × 2,274 B × 1.25) and 191 MiB. A 6 GiB host fits no refresh, 8 GiB fits 3 and 9 GiB fits
4. The user chose 7 GiB with 2 refreshes.

Before (main): api had no `mem_limit`, `MAX_REFRESHES = 4` and `TABLE_BYTES = 1 GiB` were
provisional, and the sizing test was a strict xfail that summed the bounds (`_READ_DATA` +
`_QUEUE_BYTES` alone fill the host).

## 3. Live under the limit ([limits.txt](limits.txt))

One container under `mem_limit: 4608m` ran every phase without a restart:

| phase | held max | result |
|---|---|---|
| 4 padded refreshes | 1,034 MiB | all idle |
| 8 uploads + 2 refreshes | **3,301 MiB** (≤ 3,839) | all 200 |
| 4 refreshes | 1,780 MiB | all idle |
| the 63 MB one-key attack | 3,845 MiB | refused 400 by the cells cap |
| a csv at both caps (95.9 MB, 5.99 M cells) | 3,884 MiB | 200 |

`oom_kill` stayed at 0 throughout and the container was never restarted.

Known limit: the reader child was never driven to its 2.5 GiB RLIMIT_DATA by any file within the
caps. A child that got there would leave ~74 MiB, and the kernel would then pick the largest
process. 1b-3c will carry the child's `oom_score_adj`, which needs the GATED csv_connector.

## 4. A killed refresh, then the start ([kill.txt](kill.txt))

| | before (main, `docs/proof/1b-3b-2-2/oom.txt`) | after |
|---|---|---|
| card after restart | `refreshing` for 17 min | **`failed`** at once, each table "The refresh was interrupted (the server restarted)." |
| replace the key | refused ("A refresh is running…") | **200** |
| a new refresh | refused | **202** |

The "after" column holds for both a SIGKILL and a real cgroup OOM kill (`OOMKilled=true`, dmesg
shows "Memory cgroup out of memory: Killed process … python3"). The start logs "ended 1 import
refresh(es) a stopped API left running".

## Tests changed

- `tests/test_read_gate.py::<module>` (module changed): `HOST` is 7 GiB (the host the sizing needs: 6 fits no refresh); `api` leaves `_LATER` and `_REFRESH_MEMORY` goes, so api's "has a limit" xfail is removed outright (it now has one), and the other four services keep theirs for 1b-3b-2-4. The postgres OOM docstring no longer quotes main's +3.2 GB.
- `tests/test_read_gate.py::test_the_apis_memory_limit_holds_its_reads_and_max_refreshes_at_their_measured_peaks` (body changed): the sum is now the measured peaks (`API_IDLE + UPLOAD_PEAK + MAX_REFRESHES × REFRESH_SHARE`), as the brief asked, never `_READ_DATA + _QUEUE_BYTES` (the bounds, which alone filled the host). `READER_BASE` is gone because the idle cgroup holds the forkserver.
- `tests/test_read_gate.py::test_the_apis_memory_limit_holds_its_reads_and_max_refreshes_at_their_measured_peaks` (check changed): `api >= need` became `api >= 1.2 * need`. Stronger: a limit at exactly `need` fails (plant p6).
- `tests/test_read_gate.py::test_the_apis_memory_limit_holds_its_reads_and_max_refreshes_at_their_measured_peaks` (check removed): `"mem_limit" in services["postgres"]` is already asserted by `test_every_compose_service_has_a_memory_limit[postgres]`, so this was a duplicate. `_bytes(...)` of postgres's limit still fails loudly if it goes.
- `tests/test_read_gate.py::test_the_apis_memory_limit_holds_its_reads_and_max_refreshes_at_their_measured_peaks` (decorator changed): the strict xfail is removed, which is the Part's goal (the brief: "its strict xfails must turn green").
- `tests/test_read_queue.py::test_the_readme_says_the_measured_peak_the_host_and_the_bounds` (body changed): the README's new host (7 GiB), the API's cap (4.5 GiB), the refresh measurement, and now `MAX_REFRESHES` and `TABLE_BYTES` read from the constants, so the README can't drift from them (review). It also checks the one-API-process line.
- `tests/test_read_queue.py::test_the_readme_says_the_measured_peak_the_host_and_the_bounds` (check changed): "6 GB" → "7 GiB": the host changed and is now in binary units (a 7.0 GB host is 6.5 GiB and fits no refresh: review).
- `tests/test_reader_guards.py::<module>` (module changed): one `_BOUNDS` entry added: the start-up sweep's `json.loads` of the import row's own tables and status (`OUR_JSON`, as `_import_rec` and `delete_import`). Nothing removed. The pre-push hook's guard found the call.
- `tests/test_mutation_script.py::test_a_plant_says_its_failure_line_and_a_flag_is_never_a_test` (body changed): it skips where the copy isn't a git checkout (the Linux image copies files without `.git`; a real plant is a `git worktree add`), as the file's `needs_git` tests do. It still runs on the Mac and in CI (58 passed, 4 skipped in the image).

Also changed, not flagged by the gate: the docstring of
`tests/test_imports_store.py::test_a_refresh_whose_process_died_is_interrupted_never_running_forever`
said "no startup sweep" (an earlier red-team decision). This Part reverses that decision and the
docstring now says why. Its body is unchanged, because the 17-minute rule still covers a store
that is down at start. T2's first draft named the store fixture's tables, not Stripe's; it was
fixed before its red commit was used.
