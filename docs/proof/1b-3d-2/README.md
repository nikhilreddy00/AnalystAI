# Part 1b-3d-2: proof (2026-12-22, branch `5.8c-1b-3d-2`)

Slice 2 of 1b-3d: one reader child per container (K1, the user's call), 1b-3c's gated follow-ups
on the reader, the ungated batch, and PR #70's leftovers.

| item | claim | proof |
|---|---|---|
| K1 | under compose the API and the worker each read under their own lock (`/tmp/reader.lock`), so an upload never waits behind the worker container's read (with `APP_ENV=production`; under compose's default, development, the API also runs a worker inside itself, whose reads share the API's lock: post-green audit): live, production mode, a 3-row upload during a run's 95 MiB read took 5.85 / 5.70 s on one lock and 0.06 / 0.06 s on two (B−A −5.7 s, A/A spread 0.15 s) | [live.txt](live.txt), [live_proof.py.txt](live_proof.py.txt) (the harness, kept as text: the reader guards scan every `.py`); `tests/test_read_gate.py::test_each_container_reads_under_its_own_lock` |
| root | a gone upload root is our bug: one ERROR naming it, never "missing upload"; live, in a run | [live.txt](live.txt); `tests/test_read_minors.py` |
| paths | every stored Path is checked under the root before the read, the child gets it unresolved (its O_NOFOLLOW still refuses a link, a run's read too), a loop is said, never a 500 | plants c1-c8, v1, v12-v13 in [plants.txt](plants.txt) |
| retry | a full host file table (ENFILE) anywhere in the chain, or at the result's write, is "try again" (503), and so is a full disk at the result's write (a full disk while parsing is still our bug: a 500) | plants e1-e3, v10-v11, r1-r5 |
| chat | a dataset switch checks the upload's owner before reading; a live source's outage keeps its 409, logged by its frames only (never a driver's text: a row's name); a bug is a 500 | plants h1-h2, v2-v7 |
| misc | the OOM probe, the watcher's ERROR, the CA file's atexit, the `.rc` rename, the 3 test gaps, a refused delete said | plants o1-o2, w1-w3, s1, a1-a4, v14-v16 |
| gate | 13 changed reader functions recorded clean, after two record findings (below) | [record.txt](record.txt); `mutation.py --check main` exit 0 |
| all | 52 of 52 plants caught (p1-p3: the post-green audit's surviving holdouts, now tested) | [plants.txt](plants.txt) |

**Two record findings, fixed at their cause.**
1. The first record died in mutmut's clean run after its 55 min stats phase (P58-67 recurrence).
   A reader child re-runs `__main__.__file__`, mutmut's script under mutmut, which loads its
   config from the cwd a test chdir'd into. `tests/conftest.py` drops it under mutmut only:
   [mutmut_main.txt](mutmut_main.txt) (red then green in 3 s), plants m1-m2.
2. Seven `_said` mutants survived: it runs only in the reader child, which forks from a forkserver
   mutmut started before any mutant was active, so no mutant of a child-only function ever ran.
   `_said` is now tested in the test's own process: plants r1-r5, then `_said` 10/10.

## Tests changed

- `tests/conftest.py::pytest_configure` (body changed): it now first calls `_without_launcher_main`, which drops `__main__.__file__` only under mutmut (record finding 1). Nothing it did before is changed.
- `tests/test_aws_host.py::test_a_host_still_booting_is_waited_for` (body changed): adds a check (PR #70 test gap): the boot loop sleeps between tries, 4 waits. Nothing removed.
- `tests/test_aws_host.py::test_a_launch_ssh_that_fails_still_brings_the_log_back` (body changed): adds checks (PR #70 test gap): the host is terminated and its ssh rule revoked, once each. Nothing removed.
- `tests/test_connectors_sources.py::test_a_switch_whose_earlier_upload_fails_to_read_says_so_and_logs_why` (body changed): the upload now sits in the session's own folder under a patched root, because the switch checks its owner first (1b-3c audit).
- `tests/test_connectors_sources.py::test_a_switch_whose_earlier_upload_fails_to_read_says_so_and_logs_why` (check changed): a MemoryError in the API is our bug now, a 500 with its trace, no longer a 409 "start a new analysis". The test expects the MemoryError and the ERROR log with its traceback. The reader's own memory refusal still gets the 409, asserted beside it.
- `tests/test_connectors_sources.py::test_a_switch_whose_earlier_upload_fails_to_read_says_so_and_logs_why` (check removed): the `status_code == 409` check on the MemoryError case went with that behaviour change. It moved onto the reader-refusal case, where the 409 is still right.
- `tests/test_ingestion.py::test_an_api_field_mixing_types_loads_as_text_not_a_crash` (body changed): patches `_UPLOADS_DIR` to its temp dir instead of `_validate_upload_path`. `read_untrusted` now checks every Path itself, so the old patch was dead. Same checks.
- `tests/test_phi_review_fixes.py::test_a_missing_earlier_patient_file_refuses_the_switch` (body changed): the purged file is now in the session's own folder (`_switch_session`), so the test reaches the missing-file branch rather than the owner check. It still asserts the 409.
- `tests/test_phi_review_fixes.py::test_a_version_switch_keeps_guarding_the_old_patient_names` (body changed): builds its session through the shared `_switch_session` (the upload in its owner's folder). Same checks.
- `tests/test_read_child.py::test_a_link_reaches_the_child_and_is_refused_there_in_words` (body changed): patches the root to its temp dir, since every Path is checked now. The parent's check resolves the link inside the root and lets it pass; the child's O_NOFOLLOW refusal is the guard.
- `tests/test_read_child.py::test_a_link_reaches_the_child_and_is_refused_there_in_words` (check changed): the same refusal is asserted through each entry: `read_untrusted` and a run's `CSVConnector._read` (review T1: the run's read had resolved the path, untested).
- `tests/test_read_child.py::test_a_link_reaches_the_child_and_is_refused_there_in_words` (decorator changed): the parametrize over those two entries.
- `tests/test_read_child.py::test_a_stored_upload_is_read_by_its_path_in_the_child_never_in_the_api` (body changed): patches the root to its temp dir, as above. Same checks.
- `tests/test_read_gate.py::test_the_lock_is_on_the_volume_the_api_and_the_worker_share` (deleted): renamed to `test_a_bare_hosts_lock_is_on_the_volume_the_api_and_the_worker_share`, with the same checks: unset, the lock is on `session_data`. K1 adds `test_each_container_reads_under_its_own_lock` for compose.
- `tests/test_read_queue.py::test_a_dataset_switch_the_queue_cant_take_says_try_again_never_start_over` (body changed): the upload is in the session's own folder under a patched root, and the test also asserts chat logs nothing (review T4: a full queue is no bug of ours).
- `tests/test_read_queue.py::test_a_dataset_switch_the_queue_cant_take_says_try_again_never_start_over` (check removed): the `_validate_upload_path` patch went (dead since `read_untrusted` checks every Path). No assertion was removed: `ReaderBusy` is still raised in both cases.
- `tests/test_read_queue.py::test_a_message_other_than_the_disconnect_stops_listening_said` (check removed): "the message is in the log" became "it is logged at ERROR, exactly once" (1b-3c audit: a route that broke "body read first" is our bug). The new check is stricter.
- `tests/test_read_queue.py::test_a_request_read_that_waits_past_its_bound_is_refused` (body changed): also runs with a request's `receive` set (1b-3c follow-up), so it covers the watcher's own timeout. The old case stays as `listening=False`.
- `tests/test_read_queue.py::test_a_request_read_that_waits_past_its_bound_is_refused` (decorator changed): the parametrize on `listening`.
- `tests/test_read_queue.py::test_a_stored_upload_waits_holding_no_bytes_and_a_missing_one_never_waits` (body changed): patches the root to its temp dir, as above.
- `tests/test_read_queue.py::test_a_stored_upload_waits_holding_no_bytes_and_a_missing_one_never_waits` (check changed): the missing upload's log names its path under the root (`gone.csv`), never the server's full path, and it is asserted absent (review: the server's layout in a log line). A gone root is its own ERROR, tested in `test_read_minors.py`.
- `tests/test_read_queue.py::test_an_upload_purged_while_its_read_waits_is_said_missing_by_the_child` (body changed): patches the root to its temp dir, as above. Same checks.
- `tests/test_read_queue.py::test_every_stored_upload_reaches_the_reader_as_its_path_never_its_bytes` (body changed): the upload is in the session's own folder under a patched root, and the dead `_validate_upload_path` patch went. Same checks.
- `tests/test_push_checks.py::test_the_linux_run_reads_every_test_of_linux_only_behaviour` (expected value changed): `tests/test_read_minors.py` joins the pinned list of the Linux run. Its OOM-score probe test reads `/proc` and is skipped on macOS; the pin is meant to catch exactly this. Nothing removed.
- `tests/test_reader_guards.py::<module>` (module changed): `atexit` joins the reader module's allowed stdlib imports (`sql_connector._ca_file_for` unlinks each CA file at exit). Nothing removed.
