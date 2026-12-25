"""SaaS imports in the store (5.8c, ADR-0010 amendment): an import's tables are datasets of their
own kind, versions only ever move forward, one refresh holds the row at a time, and the key is
never plain at rest. Same contract in memory and on Postgres (when TEST_PG_URL is set)."""
import os
from datetime import datetime, timedelta, timezone

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import text

from api.config import settings
from memory.session_store import (REFRESH_DEADLINE_S, InMemorySessionStore, SessionStore)

PG = os.environ.get("TEST_PG_URL")
TABLES = "analysis_sessions, dashboard_charts, datasets, dataset_versions, imports"
KEY = "rk_test_" "51CANARYimportsSTOREkey000"
T0 = datetime(2026, 11, 22, 12, 0, tzinfo=timezone.utc)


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


async def _stripe(store, uid="u1"):
    return await store.create_import(uid, vendor="stripe", account="Acme (test)", test_mode=True,
                                     secrets={"key": KEY},
                                     tables={"subscriptions": "Stripe · Subscriptions",
                                             "invoice_lines": "Stripe · Invoice lines"})


def _writer(uploads, uid="u1"):
    n = [0]

    def write() -> str:
        d = uploads / uid
        d.mkdir(exist_ok=True)
        n[0] += 1
        p = d / f"t{n[0]}.parquet"
        p.write_bytes(b"x")
        return str(p)
    return write


async def test_an_import_has_a_dataset_of_its_own_kind_per_table(store):
    imp = await _stripe(store)
    assert set(imp.tables) == {"subscriptions", "invoice_lines"}
    names = {}
    for t, did in imp.tables.items():
        ds = await store.get_dataset(did, "u1")
        assert ds.kind == "import" and ds.versions == []
        names[t] = ds.name
    assert names == {"subscriptions": "Stripe · Subscriptions",
                     "invoice_lines": "Stripe · Invoice lines"}
    assert (await store.get_import(imp.id, "u1")).secrets == {"key": KEY}
    assert await store.get_import(imp.id, "u2") is None
    assert KEY not in str(imp.public(T0))


async def test_the_key_is_never_plain_at_rest(store):
    imp = await _stripe(store)
    if isinstance(store, InMemorySessionStore):
        raw = str(store._imports[imp.id])
    else:
        async with store._engine.begin() as conn:
            raw = str((await conn.execute(text("SELECT * FROM imports"))).all())
    assert KEY not in raw and "enc:" in raw


async def test_versions_move_forward_and_nothing_new_is_the_latest_only(store, uploads):
    """Red-team 3: back to an older copy's bytes is a new version (the latest), never 'existing'
    pointing at the old one while the latest stays the stale copy."""
    imp = await _stripe(store)
    did, write = imp.tables["subscriptions"], _writer(uploads)
    add = lambda h: store.add_import_version("u1", did, content_hash=h, columns=["id"],  # noqa: E731
                                             rows=1, write_file=write, reader_version=1)
    v1, s1 = await add("a" * 64)
    same, s2 = await add("a" * 64)
    v2, s3 = await add("b" * 64)
    v3, s4 = await add("a" * 64)
    assert (s1, s2, s3, s4) == ("new_version", "unchanged", "new_version", "new_version")
    assert same.id == v1.id and v3.version == 3
    ds = await store.get_dataset(did, "u1")
    assert ds.latest.id == v3.id and [v.version for v in ds.versions] == [1, 2, 3]


async def test_an_upload_never_lands_in_an_imports_dataset(store, uploads):
    """Red-team 3: the same bytes, or the same name and columns, as an import's table."""
    imp = await _stripe(store)
    did = imp.tables["subscriptions"]
    await store.add_import_version("u1", did, content_hash="c" * 64, columns=["id"], rows=1,
                                   write_file=_writer(uploads), reader_version=1)
    # U21: asked by hash before the read, the same rule (one scope helper): never the import's
    assert await store.existing_upload("u1", content_hash="c" * 64, reader_version=1) is None
    assert await store.existing_upload("u1", content_hash="c" * 64, dataset_id=did,
                                       reader_version=1) is None
    ds, v, status = await store.register_upload(
        "u1", name="Stripe · Subscriptions", content_hash="c" * 64, columns=["id"], rows=1,
        write_file=_writer(uploads), reader_version=1)
    assert status == "new_dataset" and ds.id != did and ds.kind == "upload"
    assert await store.register_upload("u1", name="x", content_hash="d" * 64, columns=["id"],
                                       rows=1, write_file=_writer(uploads),
                                       dataset_id=did, reader_version=1) is None
    assert await store.add_import_version("u1", ds.id, content_hash="e" * 64, columns=["id"],
                                          rows=1, write_file=_writer(uploads),
                                          reader_version=1) is None
    # hash-first (1b-3d-3): an upload's dataset is never an import's "unchanged" either
    assert not await store.import_unchanged("u1", ds.id, content_hash="c" * 64,
                                            reader_version=1)


async def test_an_unchanged_table_is_known_by_its_hash_and_the_reader_that_read_it(
        store, uploads):
    """1b-3d-3 hash-first refresh: "unchanged" is asked before the reader runs: the latest's
    bytes AND the current reader (an older reader's latest is read again, then restamped in
    place as "unchanged": one version per bytes). Never for an older version, another user's, or
    a dataset gone."""
    imp = await _stripe(store)
    did, write = imp.tables["subscriptions"], _writer(uploads)
    v1, _ = await store.add_import_version("u1", did, content_hash="a" * 64, columns=["id"],
                                           rows=1, write_file=write, reader_version=1)
    await store.add_import_version("u1", did, content_hash="b" * 64, columns=["id"], rows=2,
                                   write_file=write, reader_version=1)

    async def unchanged(h, rv=1, uid="u1", dataset_id=did):
        return await store.import_unchanged(uid, dataset_id, content_hash=h, reader_version=rv)
    assert await unchanged("b" * 64) and not await unchanged("a" * 64)   # the latest only
    assert not await unchanged("b" * 64, rv=2) and not await unchanged("b" * 64, uid="u2")
    assert not await unchanged("b" * 64, rv=0)   # a rollback's older reader reads it too (h4)
    filed = []
    again, status = await store.add_import_version(
        "u1", did, content_hash="b" * 64, columns=["id", "amount"], rows=2,
        write_file=lambda: filed.append(1) or "", reader_version=2)
    assert status == "unchanged" and filed == [] and again.reader_version == 2
    latest = (await store.get_dataset(did, "u1")).latest
    assert (latest.id, latest.reader_version, latest.columns) == (again.id, 2, ["id", "amount"])
    assert await unchanged("b" * 64, rv=2) and v1.reader_version == 1
    # bytes back to an earlier version's: a new version whose stored hash carries a suffix
    # (`a-3`), still known by its bytes (test review: `_latest_is`'s suffix was never asked)
    await store.add_import_version("u1", did, content_hash="a" * 64, columns=["id"], rows=1,
                                   write_file=write, reader_version=2)
    assert await unchanged("a" * 64, rv=2) and not await unchanged("b" * 64, rv=2)
    await store.delete_import(imp.id, "u1", with_tables=True)
    assert not await unchanged("a" * 64, rv=2)


async def test_one_refresh_holds_the_row(store):
    imp = await _stripe(store)
    assert await store.claim_refresh(imp.id, "u1", "tok-a", T0) == "claimed"
    assert await store.claim_refresh(imp.id, "u1", "tok-b", T0 + timedelta(minutes=1)) == "running"
    assert await store.claim_refresh(imp.id, "u2", "tok-c", T0) is None
    # the holder writes; anyone else's write changes nothing
    assert not await store.save_refresh(imp.id, "tok-b", status={"x": 1})
    assert await store.save_refresh(imp.id, "tok-a", status={"subscriptions": {"rows": 3}},
                                    progress={"table": 1, "of": 2})
    got = await store.get_import(imp.id, "u1")
    assert got.status == {"subscriptions": {"rows": 3}} and got.progress == {"table": 1, "of": 2}
    assert await store.save_refresh(imp.id, "tok-a", state="idle", now=T0 + timedelta(minutes=2))
    got = await store.get_import(imp.id, "u1")
    assert got.state == "idle" and got.owner is None and got.progress is None
    assert got.last_success_at == T0 + timedelta(minutes=2)


async def test_a_good_refresh_waits_30_minutes_a_failed_one_doesnt(store):
    imp = await _stripe(store)
    await store.claim_refresh(imp.id, "u1", "t1", T0)
    await store.save_refresh(imp.id, "t1", state="idle", now=T0)
    assert await store.claim_refresh(imp.id, "u1", "t2", T0 + timedelta(minutes=29)) == "too_soon"
    assert await store.claim_refresh(imp.id, "u1", "t2", T0 + timedelta(minutes=31)) == "claimed"
    await store.save_refresh(imp.id, "t2", state="failed")
    assert await store.claim_refresh(imp.id, "u1", "t3", T0 + timedelta(minutes=32)) == "claimed"


async def test_at_most_three_attempts_an_hour(store):
    imp = await _stripe(store)
    for i in range(3):
        assert await store.claim_refresh(imp.id, "u1", f"t{i}", T0 + timedelta(minutes=i)) \
            == "claimed"
        await store.save_refresh(imp.id, f"t{i}", state="failed")
    assert await store.claim_refresh(imp.id, "u1", "t3", T0 + timedelta(minutes=10)) == "too_many"
    assert await store.claim_refresh(imp.id, "u1", "t3", T0 + timedelta(minutes=61)) == "claimed"


async def test_a_refresh_whose_process_died_is_interrupted_never_running_forever(store):
    """A refresh past its deadline and a margin reads as interrupted, and the next claim takes it;
    the dead one's late writes change nothing. (Red-team 4 kept this the only rule: a sweep at
    start could end a live peer's refresh. 1b-3b-2-3b added the sweep, since one API process runs
    refreshes, pinned by tests/test_rate_limits.py; this rule still covers a store down at start.)"""
    imp = await _stripe(store)
    await store.claim_refresh(imp.id, "u1", "dead", T0)
    late = T0 + timedelta(seconds=REFRESH_DEADLINE_S + 60)
    assert await store.claim_refresh(imp.id, "u1", "new", late) == "running"
    later = T0 + timedelta(seconds=REFRESH_DEADLINE_S + 3 * 60)
    got = await store.get_import(imp.id, "u1")
    assert got.public(later)["state"] == "failed" and got.public(later)["interrupted"]
    assert got.public(late)["state"] == "refreshing"
    assert await store.claim_refresh(imp.id, "u1", "new", later) == "claimed"
    assert not await store.save_refresh(imp.id, "dead", state="idle", now=later)


async def test_the_api_start_ends_every_refresh_a_dead_process_left(store):
    """1b-3b-2-3b: an OOM kill (or any SIGKILL) leaves its refresh "refreshing", its key locked, for
    the deadline and margin (docs/proof/1b-3b-2-2/oom.txt). One API process runs refreshes, so at
    its start every "refreshing" row is a dead process's: it ends as failed at once. Each table the
    dead run hadn't finished (no `as_of` or `failed_at` since its start) says interrupted with its
    last good copy kept, as a graceful shutdown's `fail()` writes. A waiter gets the same words on
    every table (its own graceful end writes only `failed`, P58-110: no process is left to say
    more). The hour's tries are kept: they brake a refresh that kills the API on every retry.
    Known window: a kill between a table's filing and its status write reads that table stale."""
    from connectors.imports import ImportFailure
    from memory.session_store import claim_verdict
    interrupted = ImportFailure("interrupted").public()
    old = (T0 - timedelta(hours=2)).isoformat()
    a = await _stripe(store)   # refreshing: table 1 done since its start, table 2 not
    await store.claim_refresh(a.id, "u1", "t0", T0 - timedelta(hours=2))
    good = {t: {"as_of": old, "rows": 5, "filed": "v1", "error": None}
            for t in ("subscriptions", "invoice_lines")}
    await store.save_refresh(a.id, "t0", status=good, state="idle", now=T0 - timedelta(hours=2))
    assert await store.claim_refresh(a.id, "u1", "ta", T0) == "claimed"
    fresh = {**good, "subscriptions": {"as_of": (T0 + timedelta(minutes=1)).isoformat(),
                                       "rows": 7, "filed": "v2", "error": None}}
    await store.save_refresh(a.id, "ta", status=fresh, progress={"table": 2, "of": 2})
    attempts = (await store.get_import(a.id, "u1")).attempts
    b = await _stripe(store)   # waiting for its turn
    await store.claim_refresh(b.id, "u1", "tb", T0)
    await store.save_refresh(b.id, "tb", progress={"queued": True}, started_at=T0)
    c = await _stripe(store)   # idle
    await store.claim_refresh(c.id, "u1", "tc", T0)
    await store.save_refresh(c.id, "tc", state="idle", now=T0)
    d = await _stripe(store)   # failed
    await store.claim_refresh(d.id, "u1", "td", T0)
    await store.save_refresh(d.id, "td", state="failed")
    e = await _stripe(store)   # deleted mid-refresh: never counted
    await store.claim_refresh(e.id, "u1", "te", T0)
    await store.delete_import(e.id, "u1", with_tables=False)
    before = {r.id: r for r in [await store.get_import(i.id, "u1") for i in (c, d)]}
    now = T0 + timedelta(minutes=5)

    assert await store.end_interrupted_refreshes(now) == 2

    got = await store.get_import(a.id, "u1")
    assert (got.state, got.owner, got.progress, got.attempts) == ("failed", None, None, attempts)
    assert got.status["subscriptions"] == fresh["subscriptions"]
    assert got.status["invoice_lines"] == {"as_of": old, "rows": 5, "error": interrupted,
                                           "failed_at": now.isoformat()}
    assert got.public(now)["state"] == "failed" and claim_verdict(got, now) == "claimed"
    assert not await store.save_refresh(a.id, "ta", state="idle", now=now)
    got = await store.get_import(b.id, "u1")
    assert (got.state, got.owner, got.progress) == ("failed", None, None)
    assert {t: s["error"] for t, s in got.status.items()} == {
        "subscriptions": interrupted, "invoice_lines": interrupted}
    for i in (c, d):
        assert await store.get_import(i.id, "u1") == before[i.id]
    assert await store.end_interrupted_refreshes(now) == 0   # once ended, nothing to end


async def test_the_start_keeps_a_tables_own_failure_and_ends_every_row_past_a_bad_stamp(store):
    """1b-3b-2-3b review (pr-test-analyzer 2, silent-failure hunt 1): a table that failed in words
    during the dead run (`failed_at` since its start) keeps its own reason; one failed before the
    start doesn't count as finished. A stamp that can't be read counts as not finished, and never
    stops the other rows from ending (one transaction: a raise would roll back every row)."""
    from connectors.imports import ImportFailure
    interrupted = ImportFailure("interrupted").public()
    too_large = ImportFailure("too_large_table").public()
    a = await _stripe(store)
    await store.claim_refresh(a.id, "u1", "ta", T0)
    own = {"error": too_large, "failed_at": (T0 + timedelta(minutes=1)).isoformat()}
    before = {"error": too_large, "failed_at": (T0 - timedelta(minutes=1)).isoformat()}
    await store.save_refresh(a.id, "ta", status={"subscriptions": own, "invoice_lines": before})
    b = await _stripe(store)
    await store.claim_refresh(b.id, "u1", "tb", T0)
    await store.save_refresh(b.id, "tb", status={"subscriptions": {"as_of": "not a time"},
                                                 "invoice_lines": {"as_of": "2026-11-22T12:00:00"}})
    now = T0 + timedelta(minutes=5)

    assert await store.end_interrupted_refreshes(now) == 2

    got = await store.get_import(a.id, "u1")
    assert got.status["subscriptions"] == own
    assert got.status["invoice_lines"]["error"] == interrupted
    got = await store.get_import(b.id, "u1")
    assert got.state == "failed"
    assert {t: s["error"] for t, s in got.status.items()} == {
        "subscriptions": interrupted, "invoice_lines": interrupted}


async def test_a_stamp_moves_the_deadline_and_an_end_still_clears_the_progress(store):
    """1b-3b-2-1 (P58-105): a refresh waiting for its turn re-stamps its claim, so it never reads
    interrupted while it waits, and its 15 minutes start at its turn."""
    imp = await _stripe(store)
    await store.claim_refresh(imp.id, "u1", "tok", T0)
    turn = T0 + timedelta(seconds=REFRESH_DEADLINE_S + 60)   # waited past deadline + margin
    assert await store.save_refresh(imp.id, "tok", progress={"queued": True}, started_at=turn)
    got = await store.get_import(imp.id, "u1")
    assert got.started_at == turn and got.progress == {"queued": True}
    assert not got.public(turn + timedelta(minutes=1))["interrupted"]
    beat = turn + timedelta(minutes=1)   # a beat alone: the progress kept (review: Postgres path)
    assert await store.save_refresh(imp.id, "tok", started_at=beat)
    got = await store.get_import(imp.id, "u1")
    assert (got.started_at, got.progress) == (beat, {"queued": True})
    turn = beat
    assert got.public(turn + timedelta(seconds=REFRESH_DEADLINE_S + 3 * 60))["interrupted"]
    # an end without started_at clears the queued marker as any progress (never left showing)
    assert await store.save_refresh(imp.id, "tok", state="failed")
    got = await store.get_import(imp.id, "u1")
    assert (got.started_at, got.progress, got.state) == (turn, None, "failed")


async def test_a_stamp_from_a_refresh_that_lost_its_row_changes_nothing(store):
    imp = await _stripe(store)
    await store.claim_refresh(imp.id, "u1", "tok", T0)
    await store.delete_import(imp.id, "u1", with_tables=False)   # the delete clears the owner
    assert not await store.save_refresh(imp.id, "tok", started_at=T0 + timedelta(hours=1))
    kept = await _stripe(store)
    await store.claim_refresh(kept.id, "u1", "mine", T0)
    assert not await store.save_refresh(kept.id, "other", started_at=T0 + timedelta(hours=1))
    assert (await store.get_import(kept.id, "u1")).started_at == T0


async def test_replace_key_keeps_the_tables_and_delete_takes_the_key_now(store, uploads):
    imp = await _stripe(store)
    assert await store.replace_import_key(imp.id, "u1", secrets={"key": "rk_test_NEWKEY123"},
                                          account="Acme", test_mode=False)
    got = await store.get_import(imp.id, "u1")
    assert got.tables == imp.tables and got.secrets == {"key": "rk_test_NEWKEY123"}
    assert not got.test_mode and got.account == "Acme"
    assert not await store.replace_import_key(imp.id, "u2", secrets={}, account="x",
                                              test_mode=True)
    kept = await _stripe(store)
    assert await store.delete_import(kept.id, "u1", with_tables=False)
    assert await store.get_import(kept.id, "u1") is None
    assert all([await store.get_dataset(d, "u1") for d in kept.tables.values()])
    assert await store.delete_import(imp.id, "u1", with_tables=True)
    assert not any([await store.get_dataset(d, "u1") for d in imp.tables.values()])
    assert [i.id for i in await store.list_imports("u1")] == []


async def test_a_delete_or_a_new_key_ends_the_running_refreshs_hold(store, uploads):
    """Audit 1 (four reviewers): a refresh kept paging with a deleted import's key and filed into
    its kept tables; a new key stayed locked out an hour behind the old key's failures."""
    kept = await _stripe(store)
    assert await store.claim_refresh(kept.id, "u1", "t1", T0) == "claimed"
    assert await store.delete_import(kept.id, "u1", with_tables=False)
    assert not await store.save_refresh(kept.id, "t1", progress={"table": 1})
    assert {(await store.get_dataset(d, "u1")).kind for d in kept.tables.values()} == {"upload"}
    imp = await _stripe(store)
    for i in range(3):
        await store.claim_refresh(imp.id, "u1", f"t{i}", T0 + timedelta(minutes=i))
        await store.save_refresh(imp.id, f"t{i}", status={"subscriptions": {
            "as_of": "2026-01-01", "error": {"code": "bad_key", "what": ""}}}, state="failed")
    assert await store.claim_refresh(imp.id, "u1", "t4", T0 + timedelta(minutes=4)) == "too_many"
    await store.replace_import_key(imp.id, "u1", secrets={"key": "rk_test_NEWKEY123"},
                                   account="Acme", test_mode=True)
    got = await store.get_import(imp.id, "u1")
    assert got.state == "idle" and got.status["subscriptions"] == {"as_of": "2026-01-01",
                                                                   "error": None}
    assert await store.claim_refresh(imp.id, "u1", "t5", T0 + timedelta(minutes=5)) == "claimed"
    await store.replace_import_key(imp.id, "u1", secrets={"key": "rk_test_NEWKEY456"},
                                   account="Acme", test_mode=True)
    assert not await store.save_refresh(imp.id, "t5", progress={"table": 1})
    for i in (6, 7):   # a working key swapped for another resets no tries (security review)
        assert await store.claim_refresh(imp.id, "u1", f"t{i}", T0 + timedelta(minutes=i)) \
            == "claimed"
        await store.save_refresh(imp.id, f"t{i}", state="failed")
    await store.replace_import_key(imp.id, "u1", secrets={"key": "rk_test_NEWKEY789"},
                                   account="Acme", test_mode=True)
    assert await store.claim_refresh(imp.id, "u1", "t9", T0 + timedelta(minutes=9)) == "too_many"


async def test_an_imports_tables_are_never_swept_as_idle(store, uploads):
    """Audit 1: a refresh that finds nothing new files no version, so a table refreshed daily
    read as idle and the retention sweep deleted it under its live import."""
    imp = await _stripe(store)
    far = datetime(2100, 1, 1, tzinfo=timezone.utc)
    assert not set(imp.tables.values()) & {d for d, _ in await store.idle_datasets(far)}
    await store.delete_import(imp.id, "u1", with_tables=False)   # kept: ordinary datasets now
    assert set(imp.tables.values()) <= {d for d, _ in await store.idle_datasets(far)}


async def test_the_hourly_attempts_start_again_after_the_hour(store):
    """Test analysis: the claim at +61 min passed whether or not the count restarted."""
    imp = await _stripe(store)
    for m in (0, 1, 2, 61, 62, 63):
        assert await store.claim_refresh(imp.id, "u1", f"t{m}", T0 + timedelta(minutes=m)) \
            == "claimed", m
        await store.save_refresh(imp.id, f"t{m}", state="failed")
    assert await store.claim_refresh(imp.id, "u1", "x", T0 + timedelta(minutes=64)) == "too_many"


async def test_an_import_whose_key_this_server_cant_read_is_said_never_fails_the_rest(
        store, monkeypatch):
    """6b L1 (the live check): the server's ENCRYPTION_KEY changed under a saved import; every
    reader 500'd (InvalidToken), so the user couldn't list, connect, replace or delete. The record
    stays: listed, said, mended by a new key, removable; its key is never used."""
    from connectors import imports as imp
    lost = await _stripe(store)
    first, second = settings.encryption_key, Fernet.generate_key().decode()
    monkeypatch.setattr(settings, "encryption_key", second)
    good = await _stripe(store)
    got = {i.id: i for i in await store.list_imports("u1")}
    assert set(got) == {lost.id, good.id} and got[good.id].secrets == {"key": KEY}
    assert got[lost.id].secrets == {}
    assert {s["error"]["code"] for s in got[lost.id].status.values()} == {"key_unreadable"}
    assert set(got[lost.id].status) == set(lost.tables)
    assert imp.said("stripe", {"code": "key_unreadable"}) == (
        "This server can't read the saved Stripe key (its encryption key changed). Replace the "
        "key to continue.")
    # a refresh refuses at once, naming why, and never calls Stripe with no key
    assert await store.claim_refresh(lost.id, "u1", "t", T0) == "claimed"

    def no_vendor(*_):
        raise AssertionError("the vendor was called with no key")
    monkeypatch.setattr(imp.VENDORS["stripe"], "client", no_vendor)
    await imp.refresh(store, await store.get_import(lost.id, "u1"), "t", None)
    after = await store.get_import(lost.id, "u1")
    assert {s["error"]["code"] for s in after.status.values()} == {"key_unreadable"}
    # the old key restored: the refresh's own word was stored (the read no longer adds it)
    monkeypatch.setattr(settings, "encryption_key", first)
    back = await store.get_import(lost.id, "u1")
    assert back.secrets == {"key": KEY}
    assert {s["error"]["code"] for s in back.status.values()} == {"key_unreadable"}
    monkeypatch.setattr(settings, "encryption_key", second)
    # a new key mends it; delete removes the other
    assert await store.replace_import_key(lost.id, "u1", secrets={"key": "rk_test_NEWKEY123"},
                                          account="Acme", test_mode=True)
    mended = await store.get_import(lost.id, "u1")
    assert mended.secrets == {"key": "rk_test_NEWKEY123"}
    assert not any(s.get("error") for s in mended.status.values())
    monkeypatch.setattr(settings, "encryption_key", Fernet.generate_key().decode())
    assert await store.delete_import(good.id, "u1", with_tables=True)
    assert await store.get_import(good.id, "u1") is None


async def test_the_window_is_the_users_choice(store):
    imp = await _stripe(store)
    assert await store.set_import_window(imp.id, "u1", "2025-11-22")
    assert (await store.get_import(imp.id, "u1")).window_from == "2025-11-22"
    assert await store.set_import_window(imp.id, "u1", None)
    assert (await store.get_import(imp.id, "u1")).window_from is None
