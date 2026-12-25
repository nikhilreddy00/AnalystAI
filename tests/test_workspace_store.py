"""Phase 5.6b workspace store: threads (create/save fence, tombstones, sidebar fields) and datasets
(upload → version rules, split, live sources, cascade). Same contract in memory and on Postgres
(when TEST_PG_URL is set)."""
import asyncio
import os
import threading
from pathlib import Path
from datetime import datetime, timedelta, timezone

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import text

from api.config import settings
from memory.session_store import (DatasetConflict, InMemorySessionStore, SessionStore,
                                  make_title)
from orchestrator.state import AnalysisSession, ConnectorConfig, ConnectorType

PG = os.environ.get("TEST_PG_URL")
TABLES = "analysis_sessions, dashboard_charts, datasets, dataset_versions"
COLS = ["date", "region", "revenue"]


@pytest.fixture(autouse=True)
def _key(monkeypatch):
    monkeypatch.setattr(settings, "encryption_key", Fernet.generate_key().decode())


@pytest.fixture
def uploads(tmp_path, monkeypatch):
    from connectors import csv_connector
    monkeypatch.setattr(csv_connector, "_UPLOADS_DIR", tmp_path)
    return tmp_path


@pytest.fixture(params=["memory", "postgres"])
async def store(request):
    if request.param == "memory":
        yield InMemorySessionStore()
        return
    if not PG:
        pytest.skip("TEST_PG_URL not set")
    s = SessionStore(PG)
    async with s._engine.begin() as conn:
        await conn.execute(text(f"DROP TABLE IF EXISTS {TABLES}"))
    await s.init()
    yield s
    async with s._engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {TABLES}"))
    await s._engine.dispose()


def _session(sid="s1", uid="u1", **kw) -> AnalysisSession:
    return AnalysisSession(session_id=sid, user_id=uid, **kw)


def _writer(uploads, name="f.csv", uid="u1"):
    calls = []

    def write() -> str:
        d = uploads / uid
        d.mkdir(exist_ok=True)
        p = d / f"{len(calls)}-{name}"
        p.write_text("x")
        calls.append(p)
        return str(p)
    return write, calls


async def _upload(store, uploads, h, name="orders", cols=COLS, uid="u1", dataset_id=None, rv=1,
                  rows=10):
    write, calls = _writer(uploads, uid=uid)
    got = await store.register_upload(uid, name=name, content_hash=h, columns=cols, rows=rows,
                                      write_file=write, dataset_id=dataset_id, reader_version=rv)
    return got, calls


# ── Threads ────────────────────────────────────────────────────────────────────

async def test_save_never_creates_a_thread(store):
    """Only POST /chat inserts: a worker's late save can't bring a deleted thread back."""
    assert await store.save(_session()) is False
    assert await store.load("s1") is None
    await store.create(_session(), title="t")
    assert await store.save(_session(status="completed")) is True
    assert (await store.load("s1")).status == "completed"


async def test_a_run_save_keeps_rename_pin_and_archive(store):
    await store.create(_session(), title="auto")
    await store.update_thread("s1", "u1", title="Board numbers", pinned=True, archived=True)
    await store.save(_session(status="completed", dataset_name="orders"))
    [t] = await store.list_sessions("u1")
    assert (t.title, t.pinned, t.archived, t.dataset_name, t.status) == (
        "Board numbers", True, True, "orders", "completed")


async def test_a_question_is_searchable_and_unarchives(store):
    await store.create(_session(), title="t")
    await store.update_thread("s1", "u1", archived=True)
    await store.note_question("s1", "revenue by region?")
    await store.note_question("s1", "and by month?")
    [t] = await store.list_sessions("u1")
    assert t.questions == "revenue by region?\nand by month?" and t.archived is False


async def test_a_tombstoned_thread_is_hidden_everywhere(store):
    from orchestrator.state import ChartConfig, ChartType, InsightReport
    s = _session(insight_report=InsightReport(
        executive_summary="x", technical_findings=[], recommended_actions=[], anomaly_alerts=[],
        proactive_questions=[], methodology_notes=""))
    await store.create(s, title="t")
    chart = ChartConfig(id="c1", chart_type=ChartType.BAR, title="c", x_key="a", y_keys=["b"],
                        data=[], source_finding="f")
    await store.pin_chart("u1", "s1", chart.model_dump())
    assert await store.get_dashboard("u1") and await store.get_latest_analysis("u1")
    assert await store.tombstone("s1", "u2") is False   # not yours
    assert await store.tombstone("s1", "u1") is True
    assert await store.tombstone("s1", "u1") is False   # already gone
    assert await store.load("s1") is None
    assert await store.get_summary("s1", "u1") is None
    assert await store.list_sessions("u1") == []
    assert await store.get_dashboard("u1") == []
    assert await store.get_latest_analysis("u1") is None
    assert await store.save(s) is False
    assert await store.update_thread("s1", "u1", title="x") is False
    assert [sid for sid, _, _ in await store.tombstoned()] == ["s1"]
    assert "s1" in await store.session_ids()   # still a row until purged
    await store.purge_session("s1")
    assert await store.count_rows(session_id="s1") == {
        "analysis_sessions": 0, "dashboard_charts": 0, "datasets": 0, "dataset_versions": 0}


async def test_summaries_are_utc_and_scoped(store):
    await store.create(_session(), title="t")
    await store.create(_session("s2", uid="u2"), title="t")
    [t] = await store.list_sessions("u1")
    assert t.updated_at.tzinfo is not None and t.updated_at.utcoffset() == timedelta(0)
    assert await store.get_summary("s2", "u1") is None


async def test_idle_threads(store):
    await store.create(_session(), title="t")
    assert await store.idle_threads(datetime.now(timezone.utc) - timedelta(days=1)) == []
    assert await store.idle_threads(datetime.now(timezone.utc) + timedelta(seconds=5)) == [
        ("s1", "u1")]


def test_titles_by_code():
    assert make_title("orders", "What drove revenue last quarter?") == \
        "orders · What drove revenue last quarter?"
    assert make_title("orders", None) == "orders"
    assert make_title(None, "  hi \n there ") == "Analysis · hi there"
    long = make_title("orders", "x" * 200)
    assert long.endswith("…") and len(long) == len("orders · ") + 60


# ── Datasets ───────────────────────────────────────────────────────────────────

async def test_same_bytes_link_to_the_existing_version_without_a_new_file(store, uploads):
    (ds, v, status), calls = await _upload(store, uploads, "H1")
    assert status == "new_dataset" and v.version == 1 and len(calls) == 1
    (ds2, v2, status2), calls2 = await _upload(store, uploads, "H1", name="renamed")
    assert (status2, ds2.id, v2.id, calls2) == ("existing", ds.id, v.id, [])


async def test_same_name_and_columns_is_a_new_version(store, uploads):
    (ds, _, _), _ = await _upload(store, uploads, "H1")
    (ds2, v2, status), _ = await _upload(store, uploads, "H2", name="ORDERS",
                                         cols=list(reversed(COLS)))
    assert (status, ds2.id, v2.version) == ("new_version", ds.id, 2)
    assert [v.version for v in (await store.get_dataset(ds.id, "u1")).versions] == [1, 2]
    # An older version's bytes again: that version, not a third one.
    (_, v1, status), _ = await _upload(store, uploads, "H1")
    assert (status, v1.version) == ("existing", 1)


async def test_same_name_other_columns_is_a_new_dataset(store, uploads):
    (ds, _, _), _ = await _upload(store, uploads, "H1")
    (ds2, v2, status), _ = await _upload(store, uploads, "H2", cols=["a", "b"])
    assert status == "new_dataset" and ds2.id != ds.id and v2.version == 1


async def test_explicit_new_version_and_ownership(store, uploads):
    (ds, _, _), _ = await _upload(store, uploads, "H1")
    (ds2, v2, status), _ = await _upload(store, uploads, "H2", name="other", cols=["a"],
                                         dataset_id=ds.id)
    assert (status, ds2.id, v2.version) == ("new_version", ds.id, 2)
    got, calls = await _upload(store, uploads, "H3", uid="u2", dataset_id=ds.id)
    assert got is None and calls == []   # another user's dataset: nothing written


async def test_existing_upload_finds_what_register_upload_would_dedup_to_and_nothing_else(
        store, uploads):
    """U21: the hash is asked before the file is read, by the same scope rule register_upload
    dedups in (one helper): any of the user's live uploads; an explicit dataset only itself;
    never another user's, a deleted one's or a non-upload's. Never writes: a lost file is a miss
    here (register_upload restores it under the lock; a delete racing this can't get its file
    written back, 1b-1 review)."""
    (ds, v, _), _ = await _upload(store, uploads, "H1")
    (other, _, _), _ = await _upload(store, uploads, "H2", name="other", cols=["a"])

    async def ask(h, uid="u1", dataset_id=None):
        got = await store.existing_upload(uid, content_hash=h, dataset_id=dataset_id,
                                          reader_version=1)
        return (got[0].id, got[1].id, got[2]) if got else None
    assert await ask("H1") == (ds.id, v.id, "existing")
    assert await ask("H1", dataset_id=ds.id) == (ds.id, v.id, "existing")
    assert await ask("H1", dataset_id=other.id) is None   # explicit: only itself
    assert await ask("H1", uid="u2") is None               # never another user's
    assert await ask("H1", uid="u2", dataset_id=ds.id) is None
    assert await ask("H9") is None
    Path(v.file_path).unlink()                              # a lost file: a miss, nothing written
    assert await ask("H1") is None and not Path(v.file_path).exists()
    (_, _, status), calls = await _upload(store, uploads, "H1")   # restored under the lock
    assert status == "existing" and len(calls) == 1 and Path(v.file_path).is_file()
    assert await store.tombstone_dataset(ds.id, "u1") == []
    assert await ask("H1") is None                          # deleted: not found


async def test_a_hash_only_in_a_deleted_dataset_makes_a_new_one(store, uploads):
    (ds, _, _), _ = await _upload(store, uploads, "H1")
    assert await store.tombstone_dataset(ds.id, "u1") == []
    (ds2, _, status), calls = await _upload(store, uploads, "H1")
    assert status == "new_dataset" and ds2.id != ds.id and len(calls) == 1


async def test_a_delete_waits_for_an_upload_being_placed(store, uploads):
    """1b-3b-1: the in-memory delete didn't take the upload lock (Postgres's does): deleted and
    purged while an upload's file was being written, the upload then filed its version on a dataset
    no longer there (KeyError) and its file stayed on disk, never purged."""
    (ds, _, _), _ = await _upload(store, uploads, "H1")
    write, _ = _writer(uploads)
    writing, release = threading.Event(), threading.Event()

    def blocked() -> str:
        writing.set()
        release.wait(10)
        return write()
    upload = asyncio.create_task(store.register_upload(
        "u1", name="orders", content_hash="H2", columns=COLS, rows=10, write_file=blocked,
        reader_version=1))
    try:
        for _ in range(500):
            if writing.is_set():
                break
            await asyncio.sleep(0.01)
        assert writing.is_set(), "the upload's write never started"
        delete = asyncio.create_task(store.tombstone_dataset(ds.id, "u1"))
        await asyncio.sleep(0.2)
        assert not delete.done(), "the delete ran while the upload was being placed"
    finally:
        release.set()   # never a blocked worker thread left behind
    assert (await upload)[2] == "new_version"
    assert await delete == []
    assert await store.purge_dataset(ds.id) is True
    assert [p for p in uploads.rglob("*") if p.is_file()] == []


async def test_a_delete_waits_for_an_import_table_being_filed(store, uploads):
    """1b-3b-1 review: the same gap for a refresh's table (Postgres's locks the dataset row)."""
    rec = await store.create_import("u1", vendor="stripe", account="acct", test_mode=True,
                                    secrets={"key": "k"}, tables={"subscriptions": "Subscriptions"})
    did = rec.tables["subscriptions"]
    write, _ = _writer(uploads)
    writing, release = threading.Event(), threading.Event()

    def blocked() -> str:
        writing.set()
        release.wait(10)
        return write()
    filing = asyncio.create_task(store.add_import_version(
        "u1", did, content_hash="H2", columns=COLS, rows=10, write_file=blocked,
        reader_version=1))
    try:
        for _ in range(500):
            if writing.is_set():
                break
            await asyncio.sleep(0.01)
        assert writing.is_set(), "the table's write never started"
        delete = asyncio.create_task(store.tombstone_dataset(did, "u1"))
        await asyncio.sleep(0.2)
        assert not delete.done(), "the delete ran while the table was being filed"
    finally:
        release.set()
    assert (await filing)[1] == "new_version"
    assert await delete == []
    assert await store.purge_dataset(did) is True
    assert [p for p in uploads.rglob("*") if p.is_file()] == []


def test_every_in_memory_filing_writes_under_the_upload_lock():
    """D1-38 recurrence (1b-3b-1): the delete-lock fix covered register_upload and missed its
    twin, add_import_version. The class: any in-memory method that writes a file (calls a
    `write_file`) does it inside `async with self._upload_lock`, as Postgres's take a lock."""
    import ast
    import inspect
    import memory.session_store as ss
    cls = next(n for n in ast.parse(inspect.getsource(ss)).body
               if isinstance(n, ast.ClassDef) and n.name == "InMemorySessionStore")

    def writes(node) -> bool:
        return any(isinstance(x, ast.Name) and x.id == "write_file" and isinstance(x.ctx, ast.Load)
                   for x in ast.walk(node))

    def locked(w: ast.AsyncWith) -> bool:
        return any(ast.unparse(i.context_expr) == "self._upload_lock" for i in w.items)
    filers, unlocked = [], []
    for fn in (n for n in cls.body if isinstance(n, ast.AsyncFunctionDef)):
        if not writes(fn):
            continue
        filers.append(fn.name)
        covered = {id(x) for w in ast.walk(fn) if isinstance(w, ast.AsyncWith) and locked(w)
                   for x in ast.walk(w)}
        if any(isinstance(x, ast.Name) and x.id == "write_file" and id(x) not in covered
               for x in ast.walk(fn)):
            unlocked.append(fn.name)
    assert {"register_upload", "add_import_version"} <= set(filers)   # no vacuous pass
    assert unlocked == []


async def test_two_identical_uploads_at_once_make_one_version(store, uploads):
    results = await asyncio.gather(*[_upload(store, uploads, "H1") for _ in range(4)])
    statuses = sorted(r[0][2] for r in results)
    assert statuses == ["existing"] * 3 + ["new_dataset"]
    assert sum(len(calls) for _, calls in results) == 1
    [(ds, n)] = await store.list_datasets("u1")
    assert len(ds.versions) == 1 and n == 0


async def test_split_undo(store, uploads):
    (ds, v1, _), _ = await _upload(store, uploads, "H1")
    (_, v2, _), _ = await _upload(store, uploads, "H2")
    with pytest.raises(DatasetConflict):
        await store.split_version(v1.id, "u1")   # version 1 is already its own dataset
    assert await store.split_version(v2.id, "u2") is None
    new = await store.split_version(v2.id, "u1")
    assert new.id != ds.id and [v.version for v in new.versions] == [1]
    assert [v.id for v in (await store.get_dataset(ds.id, "u1")).versions] == [v1.id]
    # A version with an analysis can't move: its reports cite it.
    (ds3, v3, _), _ = await _upload(store, uploads, "H3")   # same name: the newest "orders"
    assert ds3.id == new.id and v3.version == 2
    await store.create(_session(dataset_id=ds3.id, dataset_version_id=v3.id), title="t")
    with pytest.raises(DatasetConflict):
        await store.split_version(v3.id, "u1")


async def test_live_sources_are_one_dataset_per_connection(store):
    a = ConnectorConfig(type=ConnectorType.SQL, connection_string="postgresql://h1/db",
                        table_name="orders")
    b = a.model_copy(update={"connection_string": "postgresql://h2/db"})
    d1 = await store.ensure_live_dataset("u1", "orders", a)
    assert (await store.ensure_live_dataset("u1", "orders", a)).id == d1.id
    d2 = await store.ensure_live_dataset("u1", "orders", b)
    assert d2.id != d1.id   # same table name, another database
    got = await store.get_dataset(d1.id, "u1")
    assert got.kind == "live" and got.versions == []
    assert got.config.connection_string == "postgresql://h1/db"   # decrypted on read
    assert await store.get_dataset(d1.id, "u2") is None


async def test_deleting_a_dataset_cascades_to_its_threads(store, uploads):
    (ds, v, _), calls = await _upload(store, uploads, "H1")
    await store.create(_session("a", dataset_id=ds.id, dataset_version_id=v.id), title="t")
    await store.create(_session("b", dataset_id=ds.id, dataset_version_id=v.id), title="t")
    await store.create(_session("c"), title="other data")
    assert [n for _, n in await store.list_datasets("u1")] == [2]
    assert await store.tombstone_dataset(ds.id, "u2") is None
    assert sorted(await store.tombstone_dataset(ds.id, "u1")) == ["a", "b"]
    assert [t.session_id for t in await store.list_sessions("u1")] == ["c"]
    assert await store.get_dataset(ds.id, "u1") is None
    assert await store.purge_dataset(ds.id) is False   # its threads still have rows
    for sid in ("a", "b"):
        await store.purge_session(sid)
    assert await store.purge_dataset(ds.id) is True
    assert not calls[0].exists()
    assert await store.count_rows(dataset_id=ds.id) == {
        "analysis_sessions": 0, "dashboard_charts": 0, "datasets": 0, "dataset_versions": 0}


async def test_purge_never_deletes_a_file_outside_the_users_uploads(store, uploads, tmp_path):
    outside = tmp_path.parent / "keep-me.csv"
    outside.write_text("x")
    got = await store.register_upload("u1", name="x", content_hash="H", columns=["a"], rows=1,
                                      write_file=lambda: str(outside), reader_version=1)
    ds = got[0]
    await store.tombstone_dataset(ds.id, "u1")
    assert await store.purge_dataset(ds.id) is True
    assert outside.exists()


async def test_a_chart_id_pinned_by_another_user_is_not_taken_over(store):
    """Post-phase audit: the pin upsert keyed by chart id alone reassigned u1's pin to u2."""
    from orchestrator.state import ChartConfig, ChartType
    await store.create(_session(), title="t")
    await store.create(_session("s2", "u2"), title="t")
    chart = ChartConfig(id="c1", chart_type=ChartType.BAR, title="c", x_key="a", y_keys=["b"],
                        data=[], source_finding="f")
    assert await store.pin_chart("u1", "s1", chart.model_dump()) is True
    assert await store.pin_chart("u2", "s2", chart.model_dump()) is False
    assert [c["id"] for c in await store.get_dashboard("u1")] == ["c1"]
    assert await store.get_dashboard("u2") == []
    assert await store.pin_chart("u1", "s1", chart.model_dump()) is True   # re-pin: still yours


async def test_a_phi_contract_round_trips_through_the_store(store):
    """Phase 5.5: `phi` and the de-identification decisions live on the stored contract (a
    resume and the cleaning audit read them back), on psycopg and on asyncpg."""
    import pandas as pd

    from agents.ingestion_agent import build_contract, prepare_frame
    from evals import datagen
    df, _ = datagen.make("encounters", 1)
    _, contract = prepare_frame(df, build_contract(df, ConnectorType.CSV, {}), ConnectorType.CSV)
    s = _session(data_contract=contract)
    await store.create(s)
    back = await store.load("s1")
    assert back.data_contract.phi and back.data_contract.deidentification == contract.deidentification
    assert isinstance(pd.DataFrame(back.data_contract.sample_rows), pd.DataFrame)


async def test_data_saved_under_another_server_key_still_lists_and_loads(store, monkeypatch):
    """6b L1, recurred (the live check): with ENCRYPTION_KEY changed, the Datasets page, the
    Dashboard and every thread with a saved connection or guard values were a 500
    (InvalidToken). Each unreadable field stays as stored (still `enc:`: never used), every
    record still lists and loads; a readable one beside it reads as before."""
    from memory.session_store import guard_unreadable, still_encrypted
    from orchestrator.state import InsightReport
    cfg = ConnectorConfig(type=ConnectorType.SQL, connection_string="postgresql://h1/db",
                          table_name="orders")
    old = await store.ensure_live_dataset("u1", "orders", cfg)
    report = InsightReport(executive_summary="x", technical_findings=[], recommended_actions=[],
                           anomaly_alerts=[], proactive_questions=[], methodology_notes="")
    await store.create(_session("s1", connector_config=cfg, prior_pii=["Jane Doe"],
                                insight_report=report))
    monkeypatch.setattr(settings, "encryption_key", Fernet.generate_key().decode())
    new = await store.ensure_live_dataset("u1", "orders", cfg.model_copy(
        update={"connection_string": "postgresql://h2/db"}))
    await store.create(_session("s2", connector_config=cfg, prior_pii=["Ann Lee"]))
    listed = {d.id: d for d, _ in await store.list_datasets("u1")}
    assert set(listed) == {old.id, new.id}
    assert still_encrypted(listed[old.id].config) and not still_encrypted(listed[new.id].config)
    assert (await store.get_dataset(old.id, "u1")).config.connection_string.startswith("enc:")
    assert {s.session_id for s in await store.list_sessions("u1")} == {"s1", "s2"}
    lost = await store.load("s1")
    if isinstance(store, SessionStore):   # the memory store keeps threads plain (dev only)
        assert still_encrypted(lost.connector_config) and guard_unreadable(lost)
    assert (await store.load("s2")).prior_pii == ["Ann Lee"]
    assert (await store.get_latest_analysis("u1")).session_id == "s1"


def test_one_decrypt_reads_every_saved_secret():
    """6b L1 recurred: four decrypt sites, one fixed. Every read of a saved secret in the store
    goes through `_decrypt` (one rule for a key this server can't read)."""
    import re
    src = Path(__file__).parents[1].joinpath("memory", "session_store.py").read_text()
    assert len(re.findall(r"\.decrypt\(", src)) == 1, "decrypt outside _decrypt"


async def test_the_guard_values_are_encrypted_at_rest(store):
    """`prior_pii` holds every personal value of a thread's earlier data: Fernet at rest (5.5)."""
    s = _session(prior_pii=["Jane Doe", "jane@x.io"])
    await store.create(s)
    assert (await store.load("s1")).prior_pii == ["Jane Doe", "jane@x.io"]
    if isinstance(store, SessionStore):
        async with store._engine.connect() as conn:
            raw = (await conn.execute(text("SELECT data::text FROM analysis_sessions"))).scalar()
        assert "Jane Doe" not in raw and "jane@x.io" not in raw


async def test_bytes_an_older_reader_read_are_read_again_and_restamped(store, uploads):
    """1b-3d-3: "existing" without a read only for bytes the current reader read (U21's hash
    hit skipped the reader whatever rule had stored it). The re-read's place restamps the same
    version: its reader, columns and rows, no new file, no new version (one version per bytes)."""
    (ds, v, _), _ = await _upload(store, uploads, "H1", rv=1)
    assert (await store.existing_upload("u1", content_hash="H1", reader_version=1))[1].id == v.id
    assert await store.existing_upload("u1", content_hash="H1", reader_version=2) is None
    (_, again, status), calls = await _upload(store, uploads, "H1", cols=["day", "region"], rv=2,
                                              rows=11)
    assert status == "existing" and again.id == v.id and calls == []
    stored = (await store.get_dataset(ds.id, "u1")).versions
    assert [(s.id, s.reader_version, s.columns, s.rows) for s in stored] == [
        (v.id, 2, ["day", "region"], 11)]   # rows too (test review: they never changed)
    assert (await store.existing_upload("u1", content_hash="H1", reader_version=2))[1].id == v.id


async def test_bytes_a_newer_reader_read_are_read_again_after_a_rollback(store, uploads):
    """Post-green audit (h3): a stamp is the reader that read the bytes, not a level: after a
    deploy rolls the reader back (2 → 1), bytes stamped 2 are read again too (one read each),
    never trusted as "newer is fine"."""
    (_, v, _), _ = await _upload(store, uploads, "H1", rv=2)
    assert await store.existing_upload("u1", content_hash="H1", reader_version=1) is None
    (_, again, status), _ = await _upload(store, uploads, "H1", rv=1)
    assert status == "existing" and again.id == v.id and again.reader_version == 1


async def test_an_upload_is_routed_by_the_columns_the_current_reader_read(store, uploads):
    """1b-3d-3 (red team 7): the stored columns route a same-name upload to its dataset; a
    restamp keeps them the current reader's, so new bytes with those columns are a new version."""
    (ds, _, _), _ = await _upload(store, uploads, "H1", cols=["a", "b"], rv=1)
    await _upload(store, uploads, "H1", cols=["a", "c"], rv=2)   # the reader now reads a, c
    (ds2, v2, status), _ = await _upload(store, uploads, "H2", cols=["a", "c"], rv=2)
    assert status == "new_version" and ds2.id == ds.id and v2.reader_version == 2


async def test_a_version_stored_before_the_reader_version_existed_is_stale(store, uploads):
    """1b-3d-3: an existing Postgres table gains the column at start (production's upgrade), its
    rows NULL: read again once, never assumed read by the current reader."""
    if isinstance(store, InMemorySessionStore):
        pytest.skip("the ALTER is Postgres's")
    (ds, v, _), _ = await _upload(store, uploads, "H1")
    async with store._engine.begin() as conn:
        await conn.execute(text("ALTER TABLE dataset_versions DROP COLUMN reader_version"))
    await store.init()
    assert (await store.get_dataset(ds.id, "u1")).versions[0].reader_version is None
    assert await store.existing_upload("u1", content_hash="H1", reader_version=1) is None
    (_, again, status), _ = await _upload(store, uploads, "H1")
    assert status == "existing" and again.id == v.id and again.reader_version == 1


async def test_the_same_bytes_again_restore_a_lost_file(store, uploads):
    """Audit pass 3: a moved uploads volume left every thread on the dataset failing; uploading
    the identical file again must put it back where the version points."""
    (_, v, _), _ = await _upload(store, uploads, "H")
    Path(v.file_path).unlink()
    (_, again, status), calls = await _upload(store, uploads, "H")
    assert status == "existing" and again.id == v.id and Path(v.file_path).is_file()
    (_, _, _), calls = await _upload(store, uploads, "H")
    assert calls == []   # present: nothing is written
