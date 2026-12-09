# Part 6c-fixes-1b-2: proof on the real stack (2026-12-09, main at c07bf7f)

`scripts/live_check/up.sh`: production mode, asyncpg, the API and a separate worker, the real
frontend at 1440 px (agent-browser), the mocked Supabase login. Uploads only: $0.

## 1. Too many uploads: a 429 the user can read

Ten uploads through the API in one minute (all `200`), then an 11th in the browser:

![429 in the upload panel](429_upload.png)

"That's the most for now (10 a minute). Try again in 54 seconds." Five more sent by curl in the same
minute got `429 {"detail":"That's the most for now (10 a minute). Try again in 39 seconds."}`.
Before 1b-2 the body was `{"error": …}`, which `api.ts` doesn't read: the panel said "Upload failed".

## 2. One reader a host, the queue bounded: a 503 the user can read

Another process took the host's read lock (`session_data/reader.lock`, held 100 s, as a worker mid-read
would), then the same user sent five uploads by curl: they waited. The sixth:

```
HTTP/1.1 503 Service Unavailable
retry-after: 60
{"detail":"Several of your files are being read right now. Wait for one to finish, then try again."}
```

and a seventh in the browser:

![503 in the upload panel](503_busy.png)

When the lock was released (10:53:51) the five waiting uploads all finished, one after another
~0.2 s apart, none refused:

```
upload 4: 200 after 117.6 s
upload 5: 200 after 117.9 s
upload 2: 200 after 118.1 s
upload 1: 200 after 118.3 s
upload 3: 200 after 118.5 s
```

Not shown live: the 120 s wait refusal and the 16-read / 1 GiB bounds (tests:
`tests/test_read_queue.py`); two processes alternating (`tests/test_read_gate.py`, two real processes).
