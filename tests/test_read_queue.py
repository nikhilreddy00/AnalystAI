"""The reader's queue bounds (6c-fixes-1b-2, U8: a waiting read holds its bytes). Each bound sits above
the busiest ordinary case, measured first on Linux with the gate in place (colima, the 95 MB corpus
CSV, `tests/test_big_uploads.py`'s "csv 16 …" shape):
- 8 users uploading it at once: the last read done at 51.8 s with the worker idle, 77.4 s with the
  worker reading 4 of the same file between them (strict alternation); the API's own peak 508 MB,
  the container's 2,995 / 3,334 MB;
- one user's burst: an xlsx, its re-upload (still reading, so not yet known by its hash) and a link:
  3 request reads at once.
A request read past a bound is refused in words (`ReaderBusy`, 503 with Retry-After); a background
read (a run, an import's refresh) is counted and waits. Each refusal below is an ordinary input that
is just too much. Red on 4c1c766: nothing was bounded."""
from __future__ import annotations

import asyncio
import fcntl
import os

import pandas as pd
import pytest

from connectors import csv_connector as cc

MB = 2**20
CORPUS = 95 * MB   # the measured file's size


def _quick(content, suffix):
    return pd.DataFrame({"a": [1]}), {}


async def _read(user: str, content: bytes, request: bool = True):
    cc.reading_for.set((user, request))
    return await cc.read_untrusted(content, ".csv", _target=_quick)


@pytest.fixture
def held(reader_lock):
    """The host's lock held by another process's read: every read here waits at the gate (no
    child runs), so the queue fills at once."""
    fd = os.open(reader_lock, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    yield
    os.close(fd)


async def _waiting(n: int, *, size: int = 1, request: bool = True, user=None) -> list:
    tasks = [asyncio.ensure_future(_read(user or f"u{i}", b"x" * size, request)) for i in range(n)]
    await asyncio.sleep(0.2)
    return tasks


async def _end(tasks: list) -> None:
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    assert cc._turns().reads == 0 and cc._turns().bytes == 0 and not cc._turns().asked


def test_the_readme_says_the_measured_peak_the_host_and_the_bounds():
    """The host size beside its measurement (the container's peak, alternation case), and the
    proxy time covers a request's wait plus its read."""
    from pathlib import Path
    readme = (Path(__file__).resolve().parent.parent / "README.md").read_text()
    # in binary units (review: code-review 1): a "14 GB" host is 13 GiB, 0.8 GiB short of the
    # limits' sum
    from tests.test_read_gate import HOST, HOST_WITH_MEMORY
    assert "peaked at\n  **3.3 GB**" in readme
    # the host is the sum of compose's limits (tests/test_read_gate.py), said where it is sized
    # and in the quick start (1b-3b-2-4)
    plan = f"plan **{HOST // 2**30} GiB of RAM** ({HOST_WITH_MEMORY // 2**30} GiB with institutional memory)"
    assert readme.count(plan) == 2, plan
    # how memory is turned on: the model first, and a running stack's api and worker recreated
    # (each reads memory once, at its start: code-review 1)
    assert "docker compose exec ollama ollama pull nomic-embed-text" in readme
    assert "docker compose --profile memory up -d --force-recreate api worker" in readme
    assert "Docker Compose (2.20 or later)" in readme   # `required: false` (test-analyzer 7)
    assert "docker compose up --build" in readme        # NEXT_PUBLIC_* are baked at build
    assert "sized for `APP_ENV=production`" in readme   # development runs the worker in the API
    # each limit it states is compose's (test-analyzer 5)
    from tests.test_read_gate import PEAKS, _bytes, _compose
    services = _compose()["services"]
    for s in PEAKS:
        assert f"{_bytes(services[s]['mem_limit']) // 2**20:,} MiB" in readme, s
    # the host is sized in api/routes/imports.py and checked by tests/test_read_gate.py; the API's
    # limit is the one the README states (1b-3b-2-3b: 6 GB fit no refresh beside the uploads)
    assert "capped at **4.5 GiB**" in readme
    # the import numbers it states are the code's (review: pr-test-analyzer 4)
    from api.routes.imports import MAX_REFRESHES
    from connectors.imports import TABLE_BYTES
    assert f"runs {MAX_REFRESHES} at once" in readme
    assert f"more than {TABLE_BYTES // 2**20} MiB" in readme
    assert "one API process" in readme   # the start's sweep (review: code-review 3)
    assert f"Past {cc._QUEUE_READS} files waiting, {cc._QUEUE_BYTES // 2**30} GB of them, " \
           f"{cc._QUEUE_PER_USER}\n  of one user's, or {cc._QUEUE_WAIT // 60} minutes' wait" in readme
    assert (cc._QUEUE_WAIT + cc._READ_WALL) / 60 <= 4 and "requests of\n  4 minutes" in readme


def test_the_bounds_sit_above_the_measured_cases():
    assert cc._QUEUE_READS >= 2 * 8
    assert cc._QUEUE_BYTES >= 1.3 * 8 * CORPUS
    assert cc._QUEUE_PER_USER >= 3 + 2
    assert cc._QUEUE_WAIT >= 1.5 * 77.4


async def test_eight_users_uploading_the_corpus_file_at_once_all_read():
    """Must-pass (a), at its real sizes: 8 × 95 MB waiting together."""
    content = b"x" * CORPUS
    got = await asyncio.gather(*(_read(f"u{i}", content) for i in range(8)))
    assert len(got) == 8


async def test_one_users_burst_reads():
    """Must-pass (b): an xlsx, its re-upload and a link, at once."""
    got = await asyncio.gather(*(_read("u1", b"x" * MB) for _ in range(3)))
    assert len(got) == 3


async def test_the_seventeenth_read_waiting_is_refused_in_words(held):
    tasks = await _waiting(16)
    try:
        with pytest.raises(cc.ReaderBusy) as e:
            await _read("u99", b"x")
        assert e.value.detail == "queue full (reads)" and "Try again in a minute" in \
            e.value.user_message
    finally:
        await _end(tasks)


async def test_eleven_users_uploading_the_corpus_file_at_once_is_refused_at_the_eleventh(held):
    tasks = await _waiting(10, size=CORPUS)   # 950 MB waiting
    try:
        with pytest.raises(cc.ReaderBusy) as e:
            await _read("u99", b"x" * CORPUS)
        assert e.value.detail == "queue full (bytes)"
    finally:
        await _end(tasks)


async def test_a_users_sixth_read_at_once_is_refused_another_users_first_isnt(held):
    tasks = await _waiting(5, user="u1")
    try:
        with pytest.raises(cc.ReaderBusy) as e:
            await _read("u1", b"x")
        assert e.value.detail == "queue full (user)"
        other = asyncio.ensure_future(_read("u2", b"x"))
        await asyncio.sleep(0.2)
        assert not other.done()   # waiting, not refused
        tasks.append(other)
    finally:
        await _end(tasks)


@pytest.mark.parametrize("listening", [False, True])
async def test_a_request_read_that_waits_past_its_bound_is_refused(held, monkeypatch, listening):
    """1b-3c follow-up: every real request has its `receive` set, and then the read runs under the
    watcher's own timeout; its expiry must still say "queue wait", never "caller left" (the
    client is still there), and free the same way."""
    monkeypatch.setattr(cc, "_QUEUE_WAIT", 0.5)
    client = _Client()   # stays: never says it left
    cc.request_receive.set(client.receive if listening else None)
    with pytest.raises(cc.ReaderBusy) as e:
        await _read("u1", b"x")
    assert e.value.detail == "queue wait"
    assert not [t for t in asyncio.all_tasks() if "_watch" in repr(t.get_coro())]
    turns = cc._turns()
    assert turns.reads == 0 and not turns.busy and not turns.waiting


async def test_a_background_read_is_never_refused_and_waits(held, monkeypatch):
    monkeypatch.setattr(cc, "_QUEUE_WAIT", 0.5)
    tasks = await _waiting(16)
    late = asyncio.ensure_future(_read("run-user", b"x" * CORPUS, request=False))
    await asyncio.sleep(0.1)
    assert cc._turns().reads == 17   # joined a full queue
    await asyncio.sleep(1)
    assert not late.done()   # past the requests' wait (they were refused): still waiting
    assert all(isinstance(t.exception(), cc.ReaderBusy) for t in tasks)
    assert cc._turns().reads == 1
    await _end([late])


async def test_background_reads_never_fill_the_requests_count(held):
    """Security review: retries and refreshes (never refused) filling the 16 refused every upload;
    the count is of request reads, so a small upload still joins."""
    tasks = await _waiting(16, request=False)
    try:
        late = asyncio.ensure_future(_read("u1", b"x"))
        await asyncio.sleep(0.2)
        assert not late.done()   # waiting its turn, not refused
        tasks.append(late)
    finally:
        await _end(tasks)


async def test_a_users_own_reads_past_their_share_are_said_as_theirs(held, caplog):
    caplog.set_level("INFO", logger=cc.__name__)
    tasks = await _waiting(5, user="u1")
    try:
        with pytest.raises(cc.ReaderBusy) as e:
            cc.reading_for.set(("u1", True))
            cc.check_room(10)   # the upload route asks before reading the body
        assert e.value.user_message == cc._BUSY_YOURS and "queue full (user)" in caplog.text
    finally:
        await _end(tasks)


async def test_a_background_reads_bytes_count_against_a_requests_room(held):
    tasks = await _waiting(10, size=CORPUS, request=False)
    try:
        with pytest.raises(cc.ReaderBusy):
            await _read("u1", b"x" * CORPUS)
    finally:
        await _end(tasks)


async def test_a_read_after_the_lock_frees_runs_and_the_counts_return_to_zero(reader_lock):
    fd = os.open(reader_lock, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    tasks = await _waiting(3, size=MB)
    assert cc._turns().reads == 3 and cc._turns().bytes == 3 * MB
    os.close(fd)
    await asyncio.gather(*tasks)
    turns = cc._turns()
    assert (turns.reads, turns.bytes, dict(turns.asked), turns.busy) == (0, 0, {}, False)


async def test_a_stored_upload_waits_holding_no_bytes_and_a_missing_one_never_waits(held, tmp_path,
                                                                                    caplog,
                                                                                    monkeypatch):
    """1b-3c: a run's or a switch's read of a stored upload holds nothing while it waits (the child
    opens the path), so it counts no bytes against a request's room; a purged upload is said at
    once, never after its turn."""
    from agents.errors import IngestionError
    monkeypatch.setattr(cc, "_UPLOADS_DIR", tmp_path.resolve())   # 1b-3d-2: every Path is checked
    path = tmp_path / "x.csv"
    path.write_bytes(b"x" * MB)
    cc.reading_for.set(("u0", True))
    task = asyncio.ensure_future(cc.read_untrusted(path, ".csv", _target=_quick))
    try:
        await asyncio.sleep(0.2)
        assert cc._turns().reads == 1 and cc._turns().bytes == 0
        with caplog.at_level("INFO", logger=cc.logger.name), pytest.raises(IngestionError) as e:
            await asyncio.wait_for(cc.read_untrusted(tmp_path / "gone.csv", ".csv"), 5)
        assert e.value.detail == "missing upload"
        # 1b-3d-2: the log names it under the root, never the server's path (a gone root is its
        # own error)
        assert "stored upload missing (gone.csv)" in caplog.text and str(tmp_path) not in caplog.text
    finally:
        await _end([task])


async def test_an_upload_purged_while_its_read_waits_is_said_missing_by_the_child(reader_lock,
                                                                                  tmp_path,
                                                                                  monkeypatch):
    """Pre-merge audit: the parent's `is_file` passed, then the file went before the child's turn.
    The child's own open says it in the same words (never "our bug")."""
    from agents.errors import IngestionError
    monkeypatch.setattr(cc, "_UPLOADS_DIR", tmp_path.resolve())   # 1b-3d-2: every Path is checked
    path = tmp_path / "x.csv"
    path.write_bytes(b"a\n1\n")
    fd = os.open(reader_lock, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)   # another process's read holds the host
    cc.reading_for.set(("u0", True))
    task = asyncio.ensure_future(cc.read_untrusted(path, ".csv"))
    try:
        for _ in range(100):   # past the parent's check (a thread hop), waiting its turn
            if cc._turns().reads == 1:
                break
            await asyncio.sleep(0.05)
        assert cc._turns().reads == 1
        path.unlink()
    except BaseException:
        os.close(fd)
        await _end([task])   # never a read left behind on a red run (second review)
        raise
    os.close(fd)
    with pytest.raises(IngestionError) as e:
        await asyncio.wait_for(task, 30)
    assert e.value.detail == "missing upload"
    await _end([])


# ── a request whose client left stops waiting and reading (1b-3c) ─────────────────────────────

class _Client:
    """A request's ASGI `receive` once its body is read: it answers when the client leaves."""

    def __init__(self) -> None:
        self.gone, self.calls = asyncio.Event(), 0

    async def receive(self):
        self.calls += 1
        await self.gone.wait()
        return {"type": "http.disconnect"}


async def test_a_request_whose_client_left_stops_waiting_and_frees_its_place(held):
    """A closed tab kept its upload in the queue up to 120 s, holding its bytes, then read and
    stored it for no one."""
    client = _Client()
    cc.request_receive.set(client.receive)
    task = asyncio.ensure_future(_read("u0", b"x" * MB))
    await asyncio.sleep(0.2)
    assert cc._turns().reads == 1 and cc._turns().bytes == MB
    client.gone.set()
    with pytest.raises(cc.ReaderBusy) as e:
        await asyncio.wait_for(task, 3)
    assert e.value.detail == "caller left"
    await _end([])


async def test_a_request_whose_client_left_mid_read_kills_its_child(reader_lock, monkeypatch):
    from tests.test_read_child import _hang
    started = []   # pre-merge audit: a sleep(1) on a cold forkserver tested the pre-start kill
    real_start = cc._CTX.Process.start
    monkeypatch.setattr(cc._CTX.Process, "start",
                        lambda self: (real_start(self), started.append(self))[0])
    client = _Client()
    cc.request_receive.set(client.receive)
    cc.reading_for.set(("u0", True))
    task = asyncio.ensure_future(cc.read_untrusted(b"x", ".csv", _target=_hang))
    for _ in range(100):   # until the child was started (it hangs 60 s)
        if started:
            break
        await asyncio.sleep(0.1)
    assert started and started[0].is_alive()
    client.gone.set()
    with pytest.raises(cc.ReaderBusy):
        await asyncio.wait_for(task, 10)
    cc.request_receive.set(None)
    await asyncio.wait_for(_read("u1", b"a"), 10)   # the reader is free at once: the child is gone
    await _end([])


async def test_a_request_whose_client_stays_reads_and_stops_listening(reader_lock):
    client = _Client()
    cc.request_receive.set(client.receive)
    df, _ = await asyncio.wait_for(_read("u0", b"a"), 10)
    assert len(df) == 1 and client.calls == 1
    assert not [t for t in asyncio.all_tasks() if "_watch" in repr(t.get_coro())]


async def test_a_background_read_never_listens_for_a_client(reader_lock):
    """A run's or a refresh's read copied a request's context: no one waits on it to leave."""
    client = _Client()
    cc.request_receive.set(client.receive)
    await asyncio.wait_for(_read("u0", b"a", request=False), 10)
    assert client.calls == 0


async def test_a_receive_that_fails_leaves_the_read_to_finish(reader_lock, caplog):
    async def broken():
        raise RuntimeError("receive broke")
    cc.request_receive.set(broken)
    df, _ = await asyncio.wait_for(_read("u0", b"a"), 10)
    assert len(df) == 1 and "can't tell whether its caller left" in caplog.text


async def test_a_message_other_than_the_disconnect_stops_listening_said(reader_lock, caplog):
    """A route that read a file before its body: the watcher would eat its body (review)."""
    seen, never = [], asyncio.Event()

    async def body():   # one chunk, then waits, as uvicorn's does
        seen.append(1)
        if len(seen) > 1:
            await never.wait()
        return {"type": "http.request", "body": b"x", "more_body": True}
    cc.request_receive.set(body)
    df, _ = await asyncio.wait_for(_read("u0", b"a"), 10)
    assert len(df) == 1 and seen == [1]
    # 1b-3c audit: a route that broke "body read first" is our bug, said at ERROR
    assert [r.levelname for r in caplog.records
            if "its request's body was not read" in r.getMessage()] == ["ERROR"]


async def test_a_timeout_the_caller_never_caused_is_never_said_as_the_caller_leaving(reader_lock,
                                                                                    monkeypatch):
    """TimeoutError is also OSError's ETIMEDOUT (an NFS temp dir): our fault, never "caller left"
    (review)."""
    def stalled(*a, **k):
        raise TimeoutError(110, "Connection timed out")
    monkeypatch.setattr(cc.tempfile, "mkstemp", stalled)
    cc.request_receive.set(_Client().receive)
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(_read("u0", b"a"), 10)


async def test_every_request_hands_its_reads_the_requests_receive():
    from api.middleware import ReadsForRequests
    seen = []

    async def app(scope, receive, send):
        seen.append(cc.request_receive.get() is receive)

    async def receive():
        return {"type": "http.disconnect"}
    await ReadsForRequests(app)({"type": "http"}, receive, None)
    assert seen == [True] and cc.request_receive.get() is None


# ── the routes say it ──────────────────────────────────────────────────────────────────────────

async def test_an_upload_the_queue_cant_take_is_a_503_in_words_before_its_body_is_read(
        held, monkeypatch):
    from starlette.datastructures import UploadFile

    from api.rate_limit import limiter
    from orchestrator.runner import in_memory_deps
    from tests.test_workspace_api import _client
    reads = []
    real = UploadFile.read

    async def counted(self, size=-1):
        reads.append(size)
        return await real(self, size)
    monkeypatch.setattr(UploadFile, "read", counted)
    limiter.reset()
    tasks = await _waiting(16)
    try:
        async with _client(in_memory_deps()) as client:
            r = await client.post("/connectors/upload", files={"file": ("a.csv", b"a\n1\n")})
        assert r.status_code == 503 and r.headers["retry-after"] == "60"
        assert r.json()["detail"] == cc._BUSY and reads == []
    finally:
        await _end(tasks)


async def test_an_upload_whose_client_leaves_while_it_waits_frees_its_place_through_the_app(
        held, monkeypatch):
    """1b-3c follow-up: the disconnect tests set `request_receive` by hand; through the app the
    watcher listens on what BodyLimit's `counted` wraps (ReadsForRequests sets the outer one), so
    a wrapper that ate or hid the disconnect passed them. The whole stack: the body delivered,
    then the client leaves while the upload waits its turn: its place freed, nothing stored."""
    from api.rate_limit import limiter
    from orchestrator.runner import in_memory_deps
    from tests.test_workspace_api import _app
    limiter.reset()
    deps = in_memory_deps()
    boundary = "b0undary"
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"a.csv\"\r\n"
            f"Content-Type: text/csv\r\n\r\na\n1\n\r\n--{boundary}--\r\n").encode()
    gone, sent, asked = asyncio.Event(), [], []

    async def receive():
        asked.append(1)
        if len(asked) == 1:
            return {"type": "http.request", "body": body, "more_body": False}
        await gone.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
             "scheme": "http", "path": "/connectors/upload", "raw_path": b"/connectors/upload",
             "query_string": b"", "root_path": "", "server": ("t", 80), "client": ("127.0.0.1", 1),
             "headers": [(b"host", b"t"), (b"content-length", str(len(body)).encode()),
                         (b"content-type", f"multipart/form-data; boundary={boundary}".encode())]}
    task = asyncio.ensure_future(_app(deps, "u1")(scope, receive, send))
    for _ in range(100):   # the upload is waiting its turn (the lock is held)
        if cc._turns().reads == 1:
            break
        await asyncio.sleep(0.05)
    assert cc._turns().reads == 1
    gone.set()
    await asyncio.wait_for(task, 10)
    assert [m["status"] for m in sent if m["type"] == "http.response.start"] == [503]
    assert b"caller left" not in b"".join(m.get("body", b"") for m in sent)   # said in words
    assert await deps.session_store.list_datasets("u1") == []   # nothing stored for no one
    await _end([])   # its place freed: no read, no bytes, no user left in the queue


async def test_a_link_the_queue_cant_take_is_a_503_never_a_400(held, monkeypatch):
    from api.rate_limit import limiter
    from api.routes import connectors as route
    from orchestrator.runner import in_memory_deps
    from tests.test_workspace_api import _client

    async def download(url):
        return b"a\n1\n", ".csv", "a.csv"
    monkeypatch.setattr(route, "download", download)
    limiter.reset()
    tasks = await _waiting(16)
    try:
        async with _client(in_memory_deps()) as client:
            r = await client.post("/connectors/link", json={"url": "https://example.com/a.csv"})
        assert r.status_code == 503 and r.json()["detail"] == cc._BUSY
    finally:
        await _end(tasks)


async def test_a_dataset_switch_the_queue_cant_take_says_try_again_never_start_over(
        tmp_path, monkeypatch, caplog):
    """Review 1b-3d-2: and logs no ERROR: a full queue is no bug of ours (a ReaderBusy dropped
    from chat's re-raise was logged as one, the 503 unchanged)."""
    from agents.ingestion_agent import build_contract, prepare_frame
    from api.routes.chat import _last_turn_pii
    from evals import datagen
    from orchestrator.state import AnalysisSession, ConnectorConfig, ConnectorType
    df, _ = datagen.make("encounters", 1)
    _, c = prepare_frame(df, build_contract(df, ConnectorType.CSV, {}), ConnectorType.CSV)
    monkeypatch.setattr(cc, "_UPLOADS_DIR", tmp_path.resolve())
    path = cc.user_upload_dir("default") / "old.csv"   # the session's own upload
    path.parent.mkdir(parents=True)
    path.write_bytes(df.to_csv(index=False).encode())
    s = AnalysisSession(session_id="s", cleaned_data_path="x", data_contract=c,
                        connector_config=ConnectorConfig(type=ConnectorType.CSV,
                                                         file_path=str(path)))

    async def busy(*_a, **_k):
        raise cc.ReaderBusy("queue full (reads)")
    monkeypatch.setattr(cc, "read_untrusted", busy)
    with caplog.at_level("INFO", logger="api.routes.chat"), \
            pytest.raises(cc.ReaderBusy):   # api.main says it as a 503 (never the 409)
        await _last_turn_pii(s)
    assert not [r for r in caplog.records if r.name == "api.routes.chat"]
    # a live source (a Sheet): read again through ingestion, the same refusal reaches the route
    import agents.ingestion_agent as ingestion
    monkeypatch.setattr(ingestion, "seed_phi_guard", busy)
    s.connector_config = ConnectorConfig(type=ConnectorType.SHEETS, spreadsheet_id="x")
    with caplog.at_level("INFO", logger="api.routes.chat"), pytest.raises(cc.ReaderBusy):
        await _last_turn_pii(s)
    assert not [r for r in caplog.records if r.name == "api.routes.chat"]


async def test_every_stored_upload_reaches_the_reader_as_its_path_never_its_bytes(
        tmp_path, monkeypatch):
    """1b-3c S9 (pr-test-analyzer): a caller back on `read_bytes` holds the whole file in the API
    while its read waits, and every outcome test still passes: the readers' argument is the check."""
    from agents.ingestion_agent import build_contract, prepare_frame
    from api.routes.chat import _last_turn_pii
    from evals import datagen
    from orchestrator.state import AnalysisSession, ConnectorConfig, ConnectorType
    df, _ = datagen.make("encounters", 1)   # patient columns: the switch reads its earlier file
    _, contract = prepare_frame(df, build_contract(df, ConnectorType.CSV, {}), ConnectorType.CSV)
    monkeypatch.setattr(cc, "_UPLOADS_DIR", tmp_path.resolve())
    path = cc.user_upload_dir("default") / "old.csv"   # the session's own upload
    path.parent.mkdir(parents=True)
    path.write_bytes(df.to_csv(index=False).encode())
    given = []

    async def spy(source, *_a, **_k):
        given.append(source)
        raise cc.ReaderBusy("stop here")
    monkeypatch.setattr(cc, "read_untrusted", spy)
    config = ConnectorConfig(type=ConnectorType.CSV, file_path=str(path))
    with pytest.raises(cc.ReaderBusy):   # a run's read (the ingestion connector)
        await cc.CSVConnector(config)._read()
    with pytest.raises(cc.ReaderBusy):   # chat's dataset switch
        await _last_turn_pii(AnalysisSession(session_id="s", cleaned_data_path="x",
                                             data_contract=contract, connector_config=config))
    assert len(given) == 2 and all(isinstance(g, cc.Path) and g == path for g in given), given
