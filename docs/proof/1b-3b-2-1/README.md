# Part 6c-fixes-1b-3b-2-1: proof (2026-12-13, branch `5.8c-1b-3b-2-1`, the Mac, $0)

Red before each fix and green after it: [red.txt](red.txt), including the review round's. 12 plants,
all caught, each for the reason it names: [plants.txt](plants.txt).

## Tests changed

- `tests/test_imports_audit.py::<module>` (module changed): the 503 words `FULL` and `YOURS` go with the 503s; new helpers `_Held`, `QUEUED`, `_slots_of`, `_get` (every request bounded by 10 s, P58-107). No other test's helper is rebound.
- `tests/test_imports_audit.py::<module>` (module skip): additions only: the new `pytest.mark.parametrize` of `test_a_waiter_that_loses_its_row_or_store_leaves_the_line`. Nothing is skipped.
- `tests/test_imports_audit.py::held` (body changed): each held refresh now has its own gate and the run order is kept, so a test frees one refresh and reads who ran next (the old one event let every refresh go at once: it couldn't show an order). Stronger.
- `tests/test_imports_audit.py::held` (early exit): the teardown frees and drains every task under a 10 s bound (a waiter freed starts a new held refresh, so one `_settle` could wait for ever). The bound fails the test, never hides it.
- `tests/test_imports_audit.py::test_past_the_cap_a_refresh_is_a_503_that_says_when_and_changes_nothing` (deleted): the 503 is gone by design (P58-105). Replaced by `test_one_user_waits_past_their_share_and_a_full_server_queues`, which checks the same two routes (a create and a refresh past the cap) now queue, say they wait and run when a slot frees.
- `tests/test_imports_audit.py::test_one_account_never_holds_every_slot` (deleted): replaced by the same test: past their share a user's third waits while another user runs at once.
- `tests/test_imports_audit.py::test_a_create_that_fails_after_taking_its_slot_gives_it_back` (deleted): renamed `test_a_create_that_fails_takes_no_slot`. A request takes no slot now; the test still fails a create and checks the next runs at once (`h.until(1)`), a stronger check than the old 201.
- `tests/test_imports_audit.py::test_a_refresh_that_loses_its_claim_gives_its_slot_back` (deleted): renamed `test_a_refresh_that_loses_its_claim_takes_no_slot`, same checks plus the next create running at once.
- `tests/test_imports_audit.py::test_a_create_cancelled_after_taking_its_slot_gives_it_back` (deleted): renamed `test_a_create_cancelled_takes_no_slot`, same checks plus the next create running at once and one slot held.
- `tests/test_imports_audit.py::test_a_refused_key_never_takes_a_refresh_slot` (body changed): adds `h.until(1)`: the good key's refresh runs at once. Stronger.
- `tests/test_imports_audit.py::test_two_accounts_never_keep_a_third_from_importing` (decorator changed): the `xfail(strict=True)` is removed: P58-105 is fixed, so the test now passes.
- `tests/test_imports_audit.py::test_two_accounts_never_keep_a_third_from_importing` (body changed): each attacker queues a third import, and the victim's card is read ("queued"); then one attacker refresh is freed and the victim must be the next to run. Stronger.
- `tests/test_imports_audit.py::test_two_accounts_never_keep_a_third_from_importing` (check changed): the victim's 201 is now `r.status_code == 201` joined with the card's `QUEUED`. Same status, plus the card.
- `tests/test_imports_audit.py::test_two_accounts_never_keep_a_third_from_importing` (check removed): the one-line `assert (await _create(client, "victim")).status_code == 201` became the check above (same 201, kept as `r`).
- `tests/test_read_gate.py::test_an_import_refresh_reads_as_its_owner_in_the_background` (body changed): `_start` no longer takes a release (the task takes its turn), and the task now stamps its claim and re-reads its row, so the test gives it a store whose stamps land and a record with an id. It asserts the same thing: the refresh reads as its owner in the background, and the requester's context is untouched.
- `tests/test_read_gate.py::test_an_import_refresh_reads_as_its_owner_in_the_background` (early exit): the fake store's two methods return at once (no wait, no branch the test depends on); the assertion is unchanged.

## 1. Two accounts fill every slot; a third user waits and goes next (P58-105), live

`scripts/live_check/up.sh` (API in production mode on asyncpg, a separate worker, Next on :3100)
at cfa5195, with the real cap: 4 refreshes a process, 2 a user. A Stripe **test**-mode key
(`STRIPE_TEST_RESTRICTED`). Another process held `session_data/reader.lock`, as a worker in the
middle of a read would, so each running refresh fetched its pages and then waited to file them.
Three new users (tokens from the mock's secret): two attacker accounts with three imports each,
and a victim with one.

```
22:24:09 att-1: POST /api/imports -> 201 import 216d740d state refreshing (0.6 s)
22:24:10 att-1: POST /api/imports -> 201 import 370c5f2e state refreshing (0.3 s)
22:24:10 att-1: POST /api/imports -> 201 import 313b8f30 state refreshing (0.3 s)
22:24:10 att-2: POST /api/imports -> 201 import c1adc7ff state refreshing (0.3 s)
22:24:10 att-2: POST /api/imports -> 201 import d5a27a13 state refreshing (0.2 s)
22:24:11 att-2: POST /api/imports -> 201 import d61bcf94 state refreshing (0.3 s)
22:24:14 cards: {'att-1': [('refreshing', 'running'), ('refreshing', 'running'), ('refreshing', 'queued')], 'att-2': [('refreshing', 'running'), ('refreshing', 'running'), ('refreshing', 'queued')]}
22:24:14 victim: POST /api/imports -> 201 import bb3787e2 state refreshing (0.2 s)
22:24:16 victim's card: state refreshing, progress {'queued': True}, interrupted False
22:24:55 lock released
22:24:59 after the release: every import idle
22:24:59 each refresh's turn (started_at, stamped at its slot), in order:
  2026-12-14T03:24:09.682323+00:00  att-1   216d740d
  2026-12-14T03:24:10.001389+00:00  att-1   370c5f2e
  2026-12-14T03:24:10.612263+00:00  att-2   c1adc7ff
  2026-12-14T03:24:10.859097+00:00  att-2   d5a27a13
  2026-12-14T03:24:56.213993+00:00  victim  bb3787e2
  2026-12-14T03:24:56.431133+00:00  att-1   313b8f30
  2026-12-14T03:24:56.646993+00:00  att-2   d61bcf94
22:24:59 att-1 216d740d: state idle, last_success_at 2026-12-14T03:24:56.212750+00:00, errors []
(all seven: idle, a last_success_at, no table error)
```

- At 1b-3b-1 the victim's create was a 503. Here it is made at once (201) and waits.
- The victim's turn was stamped 1 ms after the first refresh ended (att-1's, 56.212). That was
  before either account's waiting third, which were queued 4 s earlier.
- Each waiting refresh's 15 minutes started at its slot (56.2–56.6), never at its click.
- `.live/api.log` holds no error.

The victim's card at 1440 px while it waited ([victim_waiting.png](victim_waiting.png)), and
after ([victim_done.png](victim_done.png)):

![waiting](victim_waiting.png)

Rerun at 1154cf8, after the review round's fixes, on a restarted stack: the same order. The
victim's turn was stamped at 03:36:11.968, the first slot that freed; the accounts' thirds went at
12.185 and 12.403. All seven were idle with no table error, and `.live/api.log` had no error.

## 2. The API restarts while a refresh waits (review round), live

At 1b-3b-2-1's first commit, a waiter cancelled by the API's shutdown wrote nothing. Its card said
"Waiting for the server" for up to 17 minutes after the restart, and a click got a 409, with
the key locked. Two reviewers found it (code-review 1, silent-failure hunt 1). At 1154cf8, the
same stack held the reader lock, two accounts filled the four slots, and a waiter queued. Then the
API got a SIGTERM (its graceful shutdown) and was started again:

```
22:36:42 a: POST /api/imports -> 201 import 2a2bc2d9
22:36:42 a: POST /api/imports -> 201 import fc0388da
22:36:42 b: POST /api/imports -> 201 import e187d490
22:36:43 b: POST /api/imports -> 201 import ec3a3946
22:36:43 w: POST /api/imports -> 201 import 75a3147c
22:36:45 waiter's card before the restart: state refreshing, progress {'queued': True}
INFO:     Shutting down
INFO:     Application shutdown complete.
22:37:01 waiter's card after the restart: state failed, progress None, interrupted False, said None
22:37:01 waiter asks again: POST refresh -> 202 refreshing
```

The card now reads "The last refresh didn't finish. The last good copy is kept." (a failed
refresh's own words, `ImportSources.tsx`), and the import refreshes again at once. Its earlier
tables stay stale: `test_a_waiting_refresh_cancelled_takes_no_slot_and_ends_as_failed`.

## 2b. c839b2a: only a refresh that waited clears its line

CI's first run on PR #56 was red (backend 3): `test_a_refresh_says_each_table_and_its_rows_as_it_goes`
read the turn's `progress={}` as the engine's first progress write. That was a refresh that never
waited, so it had no line to clear. Now the turn writes `progress` only for a refresh that waited.
The live runs above were all waiters (the victim and the restart), so what they show is unchanged.
At c839b2a: the import tests 193 passed (Postgres up), the 12 plants all caught, q3 and r2
retargeted at the new stamp (`plants.txt`'s run, rerun).

## 3. The executor's kill

Covered by the fakes in `tests/test_sandbox_output.py` (a kill raising `RuntimeError` keeps the
run's result and logs "sandbox kill failed"). No live run: reaching a kill that raises would need
the real e2b SDK to fail at cleanup, which can't be caused at $0.
