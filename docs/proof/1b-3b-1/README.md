# Part 6c-fixes-1b-3b-1: proof (2026-12-13, branch `5.8c-1b-3b-1`, the Mac, $0)

Red before each fix and green after it: [red.txt](red.txt). 21 plants, all caught:
[plants.txt](plants.txt).

## Tests changed

- `tests/test_imports_audit.py::<module>` (module changed): additions only. New constants `FULL` and `YOURS` (the 503s' exact words), the `held` fixture (refreshes held, then released and settled at teardown so a failing test never hangs) and the `_create` helper (a 10 s bound). No existing test or helper is rebound.
- `tests/test_sandbox_output.py::<module>` (module skip): additions only. The new `_Failing` fake and the module-level `pytest.mark.parametrize` lists of the new executor tests. Nothing is skipped and no existing test changed.
- `tests/test_read_gate.py::test_an_import_refresh_reads_as_its_owner_in_the_background` (body changed): `_start` now takes the slot's release. The test passes a no-op one and asserts the same thing as before: the refresh reads as its owner in the background. Not weaker. CI's first run went red on the missing argument (PR2-04).

## 1. The refresh cap on the live stack (P58-55)

`scripts/live_check/up.sh` (production mode, asyncpg, the API and a separate worker) at cd93d0f,
with the real cap: 4 refreshes a process, 2 a user. A Stripe **test**-mode key
(`STRIPE_TEST_RESTRICTED`; its account holds rows in every table, checked first). Another
process held `session_data/reader.lock`, as a worker in the middle of a read would, so each
refresh fetched its pages and then waited to file them. Three new users, a, b and c (tokens from
the mock's secret):

```
18:04:16 lock held by pid 40548 (as a worker mid-read: refreshes wait to file)
18:04:17 user a: POST /api/imports -> 201 'import 1614e0d7 state refreshing' (0.5 s)
18:04:17 user a: POST /api/imports -> 201 'import 57ccf9bd state refreshing' (0.4 s)
18:04:17 user b: POST /api/imports -> 201 'import bceef953 state refreshing' (0.2 s)
18:04:17 user b: POST /api/imports -> 201 'import c80fc05e state refreshing' (0.3 s)
running: a ['refreshing', 'refreshing'], b ['refreshing', 'refreshing']
18:04:23 user a: POST /api/imports -> 503 retry-after: 60 'Your other imports are refreshing now. Try again when one of them ends.' (0.3 s)
18:04:23 user c: POST /api/imports -> 503 retry-after: 60 'The server is running as many refreshes as it can. Try again in a minute.' (0.3 s)
user c's imports after the 503: 0
18:04:23 lock released
18:04:25 after the release: a ['idle', 'idle'], b ['idle', 'idle']
18:04:25 user c: POST /api/imports -> 201 'import 5753def0 state refreshing' (0.3 s)
```

All five refreshes succeeded (`imports.last_success_at` set, no table error); `.live/api.log` holds
no error. Before this Part, the 5th, 6th, … refreshes would all have started, each holding up to
`ROW_CAP` rows a table while it waited.

Not shown live: the browser. There is no frontend change, and `ImportSources` already shows a
non-2xx's `detail` (`api.ts`). The 4 is unmeasured (`ponytail:` in the code); 1b-3b-2 measures one
refresh's peak on Linux.

## 2. The executor against the real e2b SDK ($0: the key is refused, no sandbox is made)

`run_code("print(1)")` with a key e2b refuses, then the SDK's own create, to name what it raised.
At 1944712, a refused key was still read as "unavailable":

```
e2b-code-interpreter 2.11.14 e2b 2.67.1
error_name: SandboxUnavailable
error: Code execution sandbox unavailable. Check E2B API key and connectivity. Detail: 401: Unauthorized, please check your credentials. - Invalid API key, please visi
the SDK raised: e2b.exceptions.AuthenticationException | in E2B_ERRORS: True
```

At 6df4392, after the review (P58-106), a refused key is a setup problem:

```
e2b-code-interpreter 2.11.14 e2b 2.67.1
error_name: SandboxNotConfigured
error: Code execution sandbox unavailable. Check E2B API key and connectivity. Detail: 401: Unauthorized, please check your credentials. - Invalid API key, please visi
the SDK raised: e2b.exceptions.AuthenticationException | in E2B_ERRORS: True
```

So a narrowed `except` still catches what the real SDK raises. The fakes in
`tests/test_sandbox_output.py` cover the others: `ServiceBusyException`, rate limits, httpx's
`ConnectError`, `ReadTimeout`, `ReadError` and `RemoteProtocolError`, and the bare `Exception`
from create.

User-visible changes:
- An exception outside `E2B_ERRORS` (a bug of ours, a change in e2b's output format) now reaches
  `orchestrator/graph.py`'s `_fail` as "step stopped unexpectedly" (retryable). Before, it read
  "sandbox unavailable".
- An e2b or network failure in the middle of a run is "unavailable right now" (retryable, no
  re-ask for new code). Before, it read "the analysis code failed (RateLimitException)", or
  "took too long" for an httpx timeout.
- A refused key is "isn't set up on this server (no E2B key, or one E2B refuses)" and is never
  retried. Before, it read "try again in a few minutes".

## 3. The delete lock

Not shown live. The live stack runs on Postgres, whose delete already took the upload lock; only
the dev store lacked it. `tests/test_workspace_store.py::test_a_delete_waits_for_an_upload_being_placed`
runs on both stores. The gap on main, a purge inside it: `KeyError` and the upload's file left
on disk (`red.txt`).
