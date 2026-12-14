# Part 6c-fixes-1b-3b-2-2: proof (2026-12-14, branch `5.8c-1b-3b-2-2`, the Mac + colima, $0)

Red at each test commit and green after, the review round's included: [red.txt](red.txt). 15
plants, all caught, each for the reason it names (p1 and p2's first draft failed on a TypeError
and was rewritten): [plants.txt](plants.txt). The review round (c9f80b7) raised Postgres to
`1536m` (its own settings' budget, autovacuum included, is ~1.16 GB). OOM proof (b) was rerun on
it, with the same result.

## Tests changed

- `tests/test_rate_limits.py::<module>` (module changed): additions only: `Request` imported for the new probe route (FastAPI resolves its annotation at module level), the constants `PROXY`, `STRANGER` and the helper `_behind_uvicorn` for the two new tests. No existing test's helper is rebound.
- `tests/test_read_gate.py::<module>` (module changed): additions only: the helpers `_compose` (compose read as YAML, one reading for every test of it: D1-38's class) and `_bytes`, the constants `HOST`, `_REFRESH_MEMORY`, `_LATER` for the new memory-limit tests. No existing test's helper is rebound.
- `tests/test_read_gate.py::test_the_lock_is_on_the_volume_the_api_and_the_worker_share` (body changed): compose is read through `_compose()` (YAML) instead of counting the volume's text. Stronger: it now names the two services that mount `./session_data` (`["api", "worker"]`), where the count of 2 passed for any two lines anywhere in the file.
- `tests/test_read_gate.py::test_the_lock_is_on_the_volume_the_api_and_the_worker_share` (check changed): `compose.count("./session_data:/app/session_data") == 2` became `[services that mount it] == ["api", "worker"]`. Same claim, read by service.

## 1. One refresh's memory at ROW_CAP, measured on Linux

[rss.txt](rss.txt): colima, the production image, compose's api with the harness
([harness/](harness/stack.txt): only Stripe's socket is fake, under the production client), a
fresh container per scenario, the container's `memory.peak`.

| scenario | `memory.peak` | over idle |
|---|---|---|
| idle | 497–499 MiB | — |
| one Stripe refresh, 100,000 rows a table (the recorded real objects) | **3,668 MiB** | **+3,172 MiB** |
| 2,000 rows, real shape | 604 MiB | +106 MiB |
| 2,000 rows, Stripe's metadata maximum (50 × 500 chars) | 846 MiB | +345 MiB (×3.3) |

No `MAX_REFRESHES` fits the README's 6 GB host. The user decided on 2026-12-14 to fix the
refresh's memory first, in the next Part: rows instead of whole vendor objects, and each table
freed before the next. That Part then sizes `MAX_REFRESHES` and api's `mem_limit` from a new
measurement. Until then `MAX_REFRESHES` stays 4, the comment in `api/routes/imports.py` gives the
numbers, and api's limit tests are strict xfails. Postgres: 88 MiB measured; its config's bound is
~1.16 GB (autovacuum included), so its limit is `1536m` (`1g` before the review round).

## 2. An OOM inside api while Postgres stays up and serves

[oom.txt](oom.txt), two runs, both with Postgres on compose's new `mem_limit` (1g, and (b)
again at 1536m), `memswap_limit` equal to it and `oom_score_adj: -900`:
- (a) api capped at 2 GiB (a scratch override): one refresh was killed inside api's own cgroup
  (`CONSTRAINT_MEMCG`, the app's python3 at 1.98 GB). Docker reported `OOMKilled=true` with exit
  code 1, not 137: uv, PID 1, reports its killed child as 1. Postgres kept the same `StartedAt`
  with 0 restarts, and a new `psql` connection answered `select count(*) from imports`.
- (b) api with no limit, as compose ships it until the next Part: 4 refreshes at once ran the
  whole VM out (`CONSTRAINT_NONE, global_oom`). The kernel took the api's python3 (7.6 GB), never
  Postgres. Postgres had no restart, and a new connection answered.
- Seen on the way: after a kill, the import's card reads "refreshing" until the existing deadline
  rule (15 + 2 minutes) reads it as interrupted. Carried to the next Part.

## 3. FORWARDED_ALLOW_IPS, live

[xff.txt](xff.txt): compose's own api with the Dockerfile's CMD. The postgres container stood in
for a proxy, and its address was set in `FORWARDED_ALLOW_IPS`.
- Two clients behind the proxy got two buckets: A's 61st request was a 429, and B still got a 400.
- The Mac's `X-Forwarded-For` was ignored: its requests were keyed on the gateway, 172.18.0.1.
- Control with the variable unset: B shared the proxy's one bucket and got a 429.

## What this Part did not run

- Four refreshes at ROW_CAP under a limit: they need ~13 GB, past the VM.
- x86 (the host is aarch64 with 4 cores), and Shopify at its own maxima.
- The upload-queue worst case: it moves to the next Part with api's limit.
