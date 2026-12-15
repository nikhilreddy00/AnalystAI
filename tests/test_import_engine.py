"""The import engine's every outcome by its exact reason and words (5.8c mutation gate: the matrix
said four failures through the route; the rest were reached by no test, or tested as "it fails").
Requests go through the vendor's own host-locked client on the guarded client; only the socket is
fake (tests/fake_network.py)."""
from __future__ import annotations

import copy
import logging

import httpcore
import httpx
import pytest

import connectors.base as base
from connectors import imports as imp
from connectors.imports import ImportFailure
from tests import test_imports as _ti
from tests.fake_network import serve
from tests.test_imports import _connect, _inv, _settle, _sub, _tables, Stripe

client, _key = _ti.client, _ti._key   # the import tests' fixtures
URL = "https://api.stripe.com/v1/x"


async def _fail(coro) -> dict:
    with pytest.raises(ImportFailure) as e:
        await coro
    return e.value.public()


def _answer(*responses):
    """A vendor answering each request with the next response; the requests kept."""
    seen = []

    def handler(request):
        seen.append(request)
        return responses[min(len(seen), len(responses)) - 1]
    return handler, seen


@pytest.fixture
def waits(monkeypatch):
    """The 429 waits, recorded instead of slept."""
    got = []

    async def sleep(seconds):
        got.append(seconds)
    monkeypatch.setattr(imp.asyncio, "sleep", sleep)
    return got


async def _get(monkeypatch, *responses, dns=None, **kw):
    handler, seen = _answer(*responses)
    serve(monkeypatch, handler, dns=dns)
    async with imp.vendor_client(frozenset({"api.stripe.com"})) as c:
        return await imp.get_json(c, URL, what="Invoices", **kw), seen


# ── a failure's form ──────────────────────────────────────────────────────────────────────────

def test_a_failure_is_its_code_and_what():
    assert str(ImportFailure("bad_key")) == "bad_key"
    assert ImportFailure("bad_key").public() == {"code": "bad_key", "what": ""}


def test_a_failure_is_said_in_our_words_with_its_vendor():
    assert imp.said("stripe", {"code": "permission", "what": "Invoices"}) == \
        "The key can't read Invoices. Give it Read access to Invoices and try again."
    assert imp.said("stripe", {"code": "no such code"}) == "Something went wrong reading Stripe."
    assert imp.said("acme", {"code": "bad_key"}).startswith("acme rejected the key")
    assert imp.said("stripe", {"code": "permission"}) == \
        "The key can't read . Give it Read access to  and try again."


def test_only_the_keys_parts_are_secrets():
    assert imp.secret_values({"shop": "a.myshopify.com", "client_id": "cid", "key": "k", "n": 5,
                              "empty": ""}) == ["cid", "k"]


def test_the_vendors_client_gives_a_request_a_minute():
    assert imp.vendor_client(frozenset({"api.stripe.com"})).timeout == httpx.Timeout(60)


# ── each answer's reason ──────────────────────────────────────────────────────────────────────

async def test_a_json_object_is_read_and_sent_as_a_get(monkeypatch, waits):
    got, seen = await _get(monkeypatch, httpx.Response(200, json={"a": 1}))
    assert got == {"a": 1} and seen[0].method == "GET" and waits == []   # a good answer: no wait


@pytest.mark.parametrize("body", [b"<html>", b"[1, 2]"])
async def test_an_answer_that_isnt_a_json_object_is_the_vendor_down(monkeypatch, body):
    got = await _fail(_get(monkeypatch, httpx.Response(200, content=body)))
    assert got == {"code": "vendor_down", "what": "not JSON"}


@pytest.mark.parametrize("status, want", [
    (401, {"code": "bad_key", "what": ""}),
    (403, {"code": "permission", "what": "Invoices"}),
    (500, {"code": "vendor_down", "what": "HTTP 500"}),
])
async def test_a_status_is_its_reason(monkeypatch, status, want):
    assert await _fail(_get(monkeypatch, httpx.Response(status, json={}))) == want


async def test_a_429_is_waited_out_once_by_its_retry_after_at_most_a_minute(monkeypatch, waits):
    ok = httpx.Response(200, json={})
    for header, wait in (("3", 3), ("90", 60), ("soon", imp.RETRY_WAIT_S), (None, imp.RETRY_WAIT_S)):
        waits.clear()
        slow = httpx.Response(429, headers={"Retry-After": header} if header else {})
        _, seen = await _get(monkeypatch, slow, ok)
        assert (waits, len(seen)) == ([wait], 2), header


async def test_a_second_429_or_one_stripe_says_not_to_retry_is_said_as_rate_limited(monkeypatch,
                                                                                    waits):
    slow = httpx.Response(429, json={})
    assert await _fail(_get(monkeypatch, slow, slow)) == {"code": "rate_limited", "what": ""}
    assert waits == [imp.RETRY_WAIT_S]
    waits.clear()
    never = httpx.Response(429, headers={"Stripe-Should-Retry": "false"})
    handler, seen = _answer(never, httpx.Response(200, json={}))
    serve(monkeypatch, handler)
    async with imp.vendor_client(frozenset({"api.stripe.com"})) as c:
        assert await _fail(imp.get_json(c, URL, what="x")) == {"code": "rate_limited", "what": ""}
    assert (waits, len(seen)) == ([], 1)


@pytest.mark.parametrize("status", [500, 502, 503, 504])
async def test_a_5xx_is_asked_once_more_then_said_as_the_vendor(status, monkeypatch, waits):
    """6b S7 (6a m4): "Most are transient, so retry the request" (Shopify response codes); a Stripe
    GET is idempotent. Once, after SERVER_WAIT_S; a second 5xx is the vendor down; never when
    Stripe says not to retry; never a 4xx."""
    down, ok = httpx.Response(status, json={}), httpx.Response(200, json={"a": 1})
    got, seen = await _get(monkeypatch, down, ok)
    assert (got, len(seen), waits) == ({"a": 1}, 2, [imp.SERVER_WAIT_S])
    waits.clear()
    assert await _fail(_get(monkeypatch, down, down)) == {"code": "vendor_down",
                                                          "what": f"HTTP {status}"}
    never = httpx.Response(status, headers={"Stripe-Should-Retry": "false"})
    handler, seen = _answer(never, ok)
    serve(monkeypatch, handler)
    async with imp.vendor_client(frozenset({"api.stripe.com"})) as c:
        assert (await _fail(imp.get_json(c, URL, what="x")))["code"] == "vendor_down"
    assert len(seen) == 1
    handler, seen = _answer(httpx.Response(404, json={}), ok)
    serve(monkeypatch, handler)
    async with imp.vendor_client(frozenset({"api.stripe.com"})) as c:
        assert (await _fail(imp.get_json(c, URL, what="x")))["code"] == "vendor_down"
    assert len(seen) == 1


async def test_a_store_failure_filing_a_table_is_said_as_ours_never_the_vendors(client, monkeypatch,
                                                                              caplog):
    """6b S6 (6a m2): the vendor answered; this server couldn't file the copy. Said as ours, with
    the last good copy kept, never "Something went wrong reading Stripe"."""
    from api.routes import imports as route
    serve(monkeypatch, Stripe([_sub(1)], [_inv(1)]))

    def broken(store):
        async def file_table(*_a):
            raise OSError("No space left on device")
        return file_table
    monkeypatch.setattr(route, "_file_table", broken)
    with caplog.at_level(logging.ERROR, logger="connectors.imports"):
        body = (await _connect(client)).json()
    assert "import table not filed: stripe subscriptions" in [r.getMessage() for r in caplog.records]
    t = _tables((await client.get(f"/api/imports/{body['id']}")).json())
    assert t["subscriptions"]["error"] == {"code": "store", "what": ""}
    assert t["subscriptions"]["said"] == ("This server couldn't save the Stripe table; the last good "
                                          "copy is kept. Try again later.")


@pytest.mark.parametrize("how", ["reader", "gone"])
async def test_our_reader_refusing_our_file_or_a_vanished_dataset_is_said_as_ours(how, client,
                                                                                    monkeypatch):
    """6b R1 (S6 incomplete): the route's own failures were `unexpected`, said "Something went
    wrong reading Stripe". This server's, both: `store`."""
    from api.routes import imports as route
    from agents.errors import IngestionError
    serve(monkeypatch, Stripe([_sub(1)], [_inv(1)]))
    if how == "reader":
        async def refuse(*_a):
            raise IngestionError("not a table", "That file isn't a table.")
        monkeypatch.setattr(route, "readable_file", refuse)
    else:
        async def gone(*_a, **_k):
            return None
        monkeypatch.setattr(type(client._transport.app.state.session_store), "add_import_version",
                            gone)
    body = (await _connect(client)).json()
    t = _tables((await client.get(f"/api/imports/{body['id']}")).json())
    assert t["subscriptions"]["error"] == {"code": "store", "what": ""}, t


@pytest.mark.parametrize("raised", [OSError("connection reset"), TimeoutError()])
async def test_the_store_failing_mid_refresh_is_said_as_ours_never_slow_or_the_vendor(
        raised, monkeypatch, caplog):
    """6b R1: a store error writing the refresh's progress was `unexpected` ("reading Stripe"), an
    asyncpg timeout (a TimeoutError) `deadline` ("Stripe was too slow")."""
    from memory.session_store import ImportRecord
    import datetime as dt
    t0 = dt.datetime(2026, 12, 1, tzinfo=dt.timezone.utc)
    rec = ImportRecord(id="i", user_id="u", vendor="stripe", account="a", test_mode=True,
                       secrets={"key": "rk_test_x"}, tables={"subscriptions": "d1", "invoices": "d2"},
                       window_from=None, state="refreshing", owner="t", started_at=t0,
                       last_success_at=None, attempts=0, attempts_since=None, status={},
                       progress=None, created_at=t0)
    ends = []

    class Store:
        async def save_refresh(self, _id, _token, **fields):
            if "state" in fields:
                ends.append(fields)
                return True
            raise raised

        async def set_import_window(self, *_a):
            return True

    serve(monkeypatch, Stripe([_sub(1)], [_inv(1)]))

    async def file_table(*_a):
        return "new_version"
    with caplog.at_level(logging.ERROR, logger="connectors.imports"):
        await imp.refresh(Store(), rec, "t", file_table)
    assert {s["error"]["code"] for s in ends[-1]["status"].values()} == {"store"}, ends
    assert "import refresh not saved: stripe" in [r.getMessage() for r in caplog.records]


async def test_a_note_that_fails_never_marks_a_filed_table_failed(client, monkeypatch):
    """6b R7 (silent-failure #6): the note was read after the table was filed; its failure then
    marked the new copy failed and stale. Read before filing: a table either files whole, said
    with its note, or doesn't file."""
    filed = []
    from api.routes import imports as route
    real = route._file_table

    def counting(store):
        inner = real(store)

        async def file_table(*a):
            filed.append(a[1])
            return await inner(*a)
        return file_table
    monkeypatch.setattr(route, "_file_table", counting)

    def broken(_records):
        raise ImportFailure("schema", "presentmentCurrencyCode")
    monkeypatch.setattr(imp.STRIPE_INVOICES, "note", broken)
    serve(monkeypatch, Stripe([_sub(1)], [_inv(1)]))
    body = (await _connect(client)).json()
    t = _tables((await client.get(f"/api/imports/{body['id']}")).json())
    assert t["invoices"]["error"]["code"] == "schema"
    assert body["tables"][1]["dataset_id"] not in filed   # never filed, then called failed


async def test_a_cancelled_refresh_is_never_said_as_a_store_failure():
    """6b R11: `_filed` lets a cancellation (the deadline, a shutdown) through, never 'store'."""
    import asyncio

    import pandas as pd

    async def file_table(*_a):
        raise asyncio.CancelledError
    rec = type("R", (), {"user_id": "u", "tables": {"t": "d"}, "vendor": "stripe"})()
    table = type("T", (), {"name": "t"})()
    with pytest.raises(asyncio.CancelledError):
        await imp._filed(file_table, rec, table, pd.DataFrame({"a": [1]}))


async def test_an_answer_past_its_cap_is_too_large(monkeypatch):
    handler, _ = _answer(httpx.Response(200, content=b"x" * 100))
    serve(monkeypatch, handler)
    async with imp.vendor_client(frozenset({"api.stripe.com"})) as c:
        assert await _fail(imp.fetch(c, URL, what="x", method="GET", cap=10)) == \
            {"code": "too_large", "what": ""}


async def test_an_answer_in_an_unread_encoding_is_the_vendor_down(monkeypatch):
    odd = httpx.Response(200, content=b"x", headers={"Content-Encoding": "compress"})
    assert await _fail(_get(monkeypatch, odd)) == {"code": "vendor_down", "what": "ValueError"}


async def test_a_private_address_is_the_host_rule_and_no_answer_the_network(monkeypatch):
    ok = httpx.Response(200, json={})
    assert await _fail(_get(monkeypatch, ok, dns={"api.stripe.com": ["10.0.0.1"]})) == \
        {"code": "host", "what": ""}

    class Down(httpcore.AsyncNetworkBackend):
        async def connect_tcp(self, *a, **k):
            raise httpcore.ConnectError("refused")
    serve(monkeypatch, lambda r: ok)
    monkeypatch.setattr(base, "_NETWORK", lambda: Down())
    async with imp.vendor_client(frozenset({"api.stripe.com"})) as c:
        assert await _fail(imp.get_json(c, URL, what="x")) == {"code": "network",
                                                               "what": "ConnectError"}


# ── a declared field ──────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("record", [{}, {"a": {}}, {"a": 1}, {"a": None}])
def test_a_declared_field_missing_is_a_schema_failure_naming_it(record):
    with pytest.raises(ImportFailure) as e:
        imp.need(record, "a", "b")
    assert e.value.public() == {"code": "schema", "what": "a.b"}


def test_a_declared_field_present_is_its_value_null_included():
    assert imp.need({"a": {"b": None}}, "a", "b") is None
    assert imp.need({"a": {"b": 0}}, "a", "b") == 0


# ── the refresh: what it saves as it goes ─────────────────────────────────────────────────────

def _record(monkeypatch, client):
    """The refresh's saves and window writes, recorded as they reach the store."""
    store = client._transport.app.state.session_store
    calls = []
    save, window = store.save_refresh, store.set_import_window

    async def save_refresh(import_id, token, **fields):
        calls.append(("save", copy.deepcopy(fields)))   # the refresh's status: as it was then
        return await save(import_id, token, **fields)

    async def set_import_window(import_id, user_id, value):
        calls.append(("window", user_id, value))
        return await window(import_id, user_id, value)
    monkeypatch.setattr(store, "save_refresh", save_refresh)
    monkeypatch.setattr(store, "set_import_window", set_import_window)
    return calls


def _progress(calls):
    return [{k: v for k, v in f["progress"].items() if k != "started_at"}
            for c, *rest in calls if c == "save" for f in rest if "progress" in f]


async def test_a_refresh_says_each_table_and_its_rows_as_it_goes(client, monkeypatch):
    serve(monkeypatch, Stripe([_sub(1), _sub(2)], [_inv(1)]))
    calls = _record(monkeypatch, client)
    assert (await _connect(client)).status_code == 201
    sub, inv = "Stripe · Subscriptions", "Stripe · Invoices"
    assert _progress(calls) == [
        {"table": 1, "of": 2, "rows": 0, "name": sub},          # begun, before the key's token
        {"table": 1, "of": 2, "rows": 0, "name": sub},
        {"table": 1, "of": 2, "rows": 2, "name": sub},          # fetched, before it is filed
        {"table": 2, "of": 2, "rows": 0, "name": inv},
        {"table": 2, "of": 2, "rows": 1, "name": inv}]
    saves = [f for c, *rest in calls if c == "save" for f in rest]
    assert all("started_at" in f["progress"] for f in saves if "progress" in f)
    # each table's status saved once it is done, before the next begins
    status = [{n: s.get("rows") for n, s in f["status"].items()}
              for f in saves if "status" in f and "state" not in f]
    assert status == [{"subscriptions": 2}, {"subscriptions": 2, "invoices": 1}]
    assert not [c for c in calls if c[0] == "window"]   # no window: none written


async def test_a_window_is_written_only_when_its_day_moves_and_for_its_owner(client, monkeypatch):
    serve(monkeypatch, Stripe([_sub(1)], [_inv(1)]))
    body = (await _connect(client)).json()
    store = client._transport.app.state.session_store
    await store.set_import_window(body["id"], "u1", imp.year_back())   # today's: nothing moves
    import memory.session_store as ss
    monkeypatch.setattr(ss, "REFRESH_GAP_S", 0)
    calls = _record(monkeypatch, client)
    await client.post(f"/api/imports/{body['id']}/refresh")
    await _settle(client)
    assert [c for c in calls if c[0] == "window"] == []
    await store.set_import_window(body["id"], "u1", "2020-01-01")
    calls.clear()
    await client.post(f"/api/imports/{body['id']}/refresh")
    await _settle(client)
    assert [c for c in calls if c[0] == "window"] == [("window", "u1", imp.year_back())]


async def test_a_refresh_that_loses_its_row_writes_nothing_more(client, monkeypatch):
    """Taken over (a delete, a new key): its first refused save is its last write."""
    serve(monkeypatch, Stripe([_sub(1)], [_inv(1)]))
    store = client._transport.app.state.session_store
    real, calls = store.save_refresh, []

    async def save_refresh(import_id, token, **fields):
        calls.append(fields)
        return False if len(calls) == 3 else await real(import_id, token, **fields)
    monkeypatch.setattr(store, "save_refresh", save_refresh)
    await _connect(client)
    assert len(calls) == 3


async def test_a_first_import_whose_second_table_fails_says_so_beside_the_first(client,
                                                                                monkeypatch):
    """A table with no last good copy fails as cleanly as one with."""
    async def down(*_a, **_k):
        raise ImportFailure("vendor_down", "HTTP 503")
    monkeypatch.setattr(imp.STRIPE_INVOICES, "fetch", down)   # the key test passed; the table not
    serve(monkeypatch, Stripe([_sub(1)], [_inv(1)]))
    body = (await _connect(client)).json()
    t = _tables((await client.get(f"/api/imports/{body['id']}")).json())
    assert t["subscriptions"]["error"] is None
    assert t["invoices"]["error"] == {"code": "vendor_down", "what": "HTTP 503"}
    assert t["invoices"]["failed_at"]


async def test_a_failure_before_the_tables_fails_every_table_by_its_reason(client, monkeypatch,
                                                                          caplog):
    """The key's token (an ImportFailure) or anything else before a table is fetched."""
    serve(monkeypatch, Stripe([_sub(1)], [_inv(1)]))
    body = (await _connect(client)).json()
    import memory.session_store as ss
    monkeypatch.setattr(ss, "REFRESH_GAP_S", 0)
    for raised, want in ((ImportFailure("bad_key"), {"code": "bad_key", "what": ""}),
                         (RuntimeError("boom"), {"code": "unexpected", "what": ""})):
        async def auth(*_a, raised=raised):
            raise raised
        monkeypatch.setattr(imp.VENDORS["stripe"], "auth", auth)
        caplog.clear()
        with caplog.at_level(logging.ERROR, logger="connectors.imports"):
            await client.post(f"/api/imports/{body['id']}/refresh")
            await _settle(client)
        t = _tables((await client.get(f"/api/imports/{body['id']}")).json())
        assert [t[n]["error"] for n in ("subscriptions", "invoices")] == [want, want]
        logged = [r.getMessage() for r in caplog.records]
        assert logged == ([] if want["code"] == "bad_key" else ["import refresh failed: stripe"])


async def test_a_deadline_after_the_first_table_keeps_the_first_tables_refresh(client,
                                                                              monkeypatch):
    serve(monkeypatch, Stripe([_sub(1)], [_inv(1)]))
    real = imp.STRIPE_INVOICES.fetch

    async def slow(*a, **k):
        raise TimeoutError
    monkeypatch.setattr(imp.STRIPE_INVOICES, "fetch", slow)
    body = (await _connect(client)).json()
    monkeypatch.setattr(imp.STRIPE_INVOICES, "fetch", real)
    t = _tables((await client.get(f"/api/imports/{body['id']}")).json())
    assert t["subscriptions"]["error"] is None
    assert t["invoices"]["error"] == {"code": "deadline", "what": ""}


async def test_a_tables_unexpected_error_is_logged_by_vendor_and_table(client, monkeypatch, caplog):
    async def broken(*_a, **_k):
        raise KeyError("a field Stripe dropped")
    monkeypatch.setattr(imp.STRIPE_INVOICES, "fetch", broken)
    serve(monkeypatch, Stripe([_sub(1)], [_inv(1)]))
    with caplog.at_level(logging.ERROR, logger="connectors.imports"):
        await _connect(client)
    assert [r.getMessage() for r in caplog.records] == ["import table failed: stripe invoices"]


async def test_the_refreshs_last_write_failing_is_logged(client, monkeypatch, caplog):
    serve(monkeypatch, Stripe([_sub(1)], [_inv(1)]))
    store = client._transport.app.state.session_store
    real = store.save_refresh

    async def save_refresh(import_id, token, **fields):
        if "state" in fields:
            raise ConnectionError("the store went away")
        return await real(import_id, token, **fields)
    monkeypatch.setattr(store, "save_refresh", save_refresh)
    with caplog.at_level(logging.ERROR, logger="connectors.imports"):
        await _connect(client)
    assert [r.getMessage() for r in caplog.records] == ["import refresh's end not saved: stripe"]


# ── 1b-3b-2-3: what a refresh holds (rows, never the vendor's objects) and its bytes budget ──────
# Measured before (docs/proof/1b-3b-2-2/rss.txt): a Stripe refresh at ROW_CAP held +3.2 GB, its
# whole objects kept until the frame, and objects at Stripe's metadata maximum ~3.3x that.

_PAD = "x" * 500   # Stripe: metadata values up to 500 characters (10 keys here: the test's time)


def _padded_sub(i: int) -> dict:
    s = _sub(i)
    meta = {f"k{k}": _PAD for k in range(10)}
    s["metadata"], s["customer"]["metadata"] = meta, meta
    for it in s["items"]["data"]:
        it["metadata"] = meta
    return s


def _padded_inv(i: int) -> dict:
    return {**_inv(i), "metadata": {f"k{k}": _PAD for k in range(10)}}


def _shop_order(o: int, padded: bool) -> dict:
    from tests.test_import_shopify import _order
    order = _order(o, lines=2)
    if padded:   # a field the query didn't ask for: no column reads it
        order["note"] = _PAD * 10
        for ln in order["_lines"]:
            ln["customAttributes"] = _PAD * 10
    return order


def _import_rec(vendor: str):
    import datetime as dt

    from memory.session_store import ImportRecord
    from tests.test_import_shopify import SECRETS
    t0 = dt.datetime(2026, 12, 1, tzinfo=dt.timezone.utc)
    secrets, tables = ({"key": _ti.KEY}, {"subscriptions": "d1", "invoices": "d2"}) \
        if vendor == "stripe" else (SECRETS, {"orders": "d3"})
    return ImportRecord(id="i", user_id="u", vendor=vendor, account="a", test_mode=True,
                        secrets=secrets, tables=tables, window_from=None, state="refreshing",
                        owner="t", started_at=t0, last_success_at=None, attempts=0,
                        attempts_since=None, status={}, progress=None, created_at=t0)


class _Held:
    """A store the refresh owns throughout; its last write kept."""

    def __init__(self):
        self.end = None

    async def save_refresh(self, _id, _token, **fields):
        if "state" in fields:
            self.end = fields
        return True

    async def set_import_window(self, *_a):
        return True


def _vendor_at(vendor: str, n: int, padded: bool):
    if vendor == "stripe":
        sub, inv = (_padded_sub, _padded_inv) if padded else (_sub, _inv)
        return Stripe([sub(i) for i in range(1, n + 1)], [inv(i) for i in range(1, n + 1)])
    from tests.test_import_shopify import Shop
    return Shop([_shop_order(1000 + o, padded) for o in range(n // 2)])   # two lines an order


async def _held_most(monkeypatch, vendor: str, n: int, padded: bool) -> int:
    """The most bytes a refresh holds (tracemalloc's current, the baseline taken before it
    starts) as each request is sent and as each table is filed: what it keeps between pages,
    with at most the last page read (one page, the same at any size)."""
    import gc
    import tracemalloc
    answer = _vendor_at(vendor, n, padded)
    held = []

    def measured(request):
        held.append(tracemalloc.get_traced_memory()[0] - base)
        return answer(request)
    serve(monkeypatch, measured)

    async def file_table(_uid, _ds, frame):
        held.append(tracemalloc.get_traced_memory()[0] - base)
        return "new_version"
    gc.collect()
    ours = not tracemalloc.is_tracing()   # (never stop a run's own -X tracemalloc)
    tracemalloc.start()
    try:
        base = tracemalloc.get_traced_memory()[0]
        store = _Held()
        await imp.refresh(store, _import_rec(vendor), "t", file_table)
    finally:
        if ours:
            tracemalloc.stop()
    assert store.end["state"] == "idle", store.end
    return max(held)


@pytest.mark.parametrize("vendor", ["stripe", "shopify"])
async def test_a_refreshs_memory_grows_with_rows_never_with_the_vendors_objects(monkeypatch, vendor):
    """1b-3b-2-3 item 1: each record is cut down to its table's values as its page arrives, so
    fields no column reads (metadata at its maximum, a field the vendor adds) cost nothing kept.
    Slopes between two sizes: what both runs share (the app, the client) cancels; a first
    refresh warms what a process does once (lazy imports, caches: ~0.8 MB, measured)."""
    await _held_most(monkeypatch, vendor, 100, False)

    async def slope(padded):
        return (await _held_most(monkeypatch, vendor, 2000, padded)
                - await _held_most(monkeypatch, vendor, 1000, padded))
    real, padded = await slope(False), await slope(True)
    assert real > 0
    # measured: Stripe ~0.76 (its padded pages are fewer objects held between requests), Shopify
    # ~1.0; main: 5.6 and 2.6. The floor catches a measure that stopped seeing the rows at all.
    assert 0.5 * real < padded <= 1.25 * real, (real, padded)


async def test_a_tables_frame_is_freed_before_the_next_table_is_fetched(monkeypatch):
    """1b-3b-2-3 item 1: the previous table's rows and frame were still referenced (the loop's
    locals) while the next table was fetched: two tables held at once."""
    import gc
    import weakref
    stripe = Stripe([_sub(i) for i in range(1, 6)], [_inv(i) for i in range(1, 6)])
    first, seen = [], []

    def handler(request):
        if request.url.path == "/v1/invoices" and not seen:
            gc.collect()
            seen.append(first[0]() is None)
        return stripe(request)
    serve(monkeypatch, handler)

    async def file_table(_uid, _ds, frame):
        if not first:
            first.append(weakref.ref(frame))
        return "new_version"
    store = _Held()
    await imp.refresh(store, _import_rec("stripe"), "t", file_table)
    assert store.end["state"] == "idle", store.end
    assert seen == [True], "the subscriptions frame was alive when invoices were fetched"


def _long_inv(i: int) -> dict:
    return {**_inv(i), "customer_email": f"c{i}@" + "e" * 20_000 + ".com"}   # a column it reads


async def test_a_table_past_its_bytes_budget_fails_too_large_in_words_and_keeps_its_last_copy(
        monkeypatch):
    """1b-3b-2-3 item 2: ROW_CAP bounds rows, not bytes. Past the table's budget the table fails
    in words (never a cut, never filed), stops asking at the page that crossed, and the other
    table still refreshes."""
    monkeypatch.setattr(imp, "TABLE_BYTES", 60_000, raising=False)
    stripe = Stripe([_sub(i) for i in range(1, 4)], [_long_inv(i) for i in range(1, 251)])
    serve(monkeypatch, stripe)
    filed = []

    async def file_table(_uid, ds, frame):
        filed.append(ds)
        return "new_version"
    store = _Held()
    await imp.refresh(store, _import_rec("stripe"), "t", file_table)
    status = store.end["status"]
    assert status["invoices"]["error"] == {"code": "too_large_table", "what": "Invoices"}, status
    assert status["subscriptions"]["error"] is None and filed == ["d1"]
    assert store.end["state"] == "failed"
    assert [p for p, _ in stripe.seen].count("/v1/invoices") == 1   # no page past the crossing one
    assert imp.said("stripe", status["invoices"]["error"]) == (
        "Stripe's Invoices hold more than this server imports at once, so this table wasn't "
        "updated; the last good copy is kept. Or import the last 12 months only.")
    assert imp.said("shopify", {"code": "too_large_table", "what": "Orders"}) == (
        "Shopify's Orders hold more than this server imports at once, so this table wasn't "
        "updated; the last good copy is kept.")   # (a window of its own: no 12-month choice)


async def test_shopify_orders_past_the_budget_fail_too_large(monkeypatch):
    from tests.test_import_shopify import Shop, _order
    monkeypatch.setattr(imp, "TABLE_BYTES", 60_000, raising=False)
    orders = [_order(1000 + o, lines=2) for o in range(60)]
    for o in orders:
        o["tags"] = ["t" * 255] * 40   # Shopify: up to 250 tags of 255 characters
    shop = Shop(orders)
    serve(monkeypatch, shop)
    store = _Held()

    async def never(*_a):
        raise AssertionError("a table past its budget was filed")
    await imp.refresh(store, _import_rec("shopify"), "t", never)
    assert store.end["status"]["orders"]["error"] == {"code": "too_large_table", "what": "Orders"}
    assert [k for k, _ in shop.asked].count("orders") == 1   # no page past the crossing one


async def test_rows_summing_exactly_to_the_budget_file_and_one_byte_more_refuses(monkeypatch):
    """The budget's boundary: held bytes equal to TABLE_BYTES file; one over refuses."""
    serve(monkeypatch, Stripe([], [_inv(i) for i in range(1, 6)]))
    async with imp.vendor_client(frozenset({"api.stripe.com"})) as c:
        headers = await imp._stripe_auth(c, {"key": _ti.KEY})
        rows, _ = await imp.STRIPE_INVOICES.rows(c, headers, None)
        total = sum(imp._held(r) for r in rows)
        monkeypatch.setattr(imp, "TABLE_BYTES", total)
        assert len((await imp.STRIPE_INVOICES.rows(c, headers, None))[0]) == 5
        monkeypatch.setattr(imp, "TABLE_BYTES", total - 1)
        with pytest.raises(ImportFailure) as e:
            await imp.STRIPE_INVOICES.rows(c, headers, None)
    assert e.value.public() == {"code": "too_large_table", "what": "Invoices"}


def test_the_12_month_hint_is_never_given_to_an_import_already_on_the_last_12_months():
    """1b-3b-2-3 review (silent-failure hunt 1): an import already on "the last 12 months" was
    told to import the last 12 months, for a deadline as for a table too large."""
    import datetime as dt
    now = dt.datetime(2026, 12, 2, tzinfo=dt.timezone.utc)
    for code in ("too_large_table", "deadline"):
        rec = _import_rec("stripe")
        rec.state, rec.status = "failed", {"invoices": {
            "as_of": "2026-11-01T00:00:00+00:00", "error": {"code": code, "what": "Invoices"}}}
        assert "12 months" in " ".join(imp.table_state(rec, "invoices", now)["notes"])
        rec.window_from = "2025-12-02"
        assert "12 months" not in " ".join(imp.table_state(rec, "invoices", now)["notes"]), code


async def test_product_names_count_toward_the_budget_and_every_product_is_named(monkeypatch):
    """1b-3b-2-3 review (security review, silent-failure hunt 3): every product's name was held
    outside the budget (100k names before any subscription), and the product list stopped at
    ROW_CAP products, leaving a later product's items with a blank Product, said nowhere."""
    from tests.test_import_stripe import _rows
    named = [{"id": f"prod_{k}", "name": f"P{k}" + "n" * 20_000} for k in range(3)]
    monkeypatch.setattr(_ti, "PRODUCTS", named)
    monkeypatch.setattr(imp, "TABLE_BYTES", 40_000)
    with pytest.raises(ImportFailure) as e:
        await _rows(monkeypatch, imp.STRIPE_SUBSCRIPTIONS, Stripe([_sub(1)]))
    assert e.value.public() == {"code": "too_large_table", "what": "Subscriptions"}
    monkeypatch.setattr(_ti, "PRODUCTS", [{"id": f"prod_{k}", "name": f"P{k}"} for k in range(3)])
    monkeypatch.setattr(imp, "TABLE_BYTES", 2**30)
    monkeypatch.setattr(imp, "ROW_CAP", 2)
    sub = _sub(1)
    sub["items"]["data"][0]["price"]["product"] = "prod_2"   # the third product: past ROW_CAP
    rows, _ = await _rows(monkeypatch, imp.STRIPE_SUBSCRIPTIONS, Stripe([sub]))
    assert imp.STRIPE_SUBSCRIPTIONS.frame(rows)["Product"].tolist() == ["P2"]


def test_a_rows_fact_is_counted_with_what_it_holds():
    """1b-3b-2-3 review: `_held` counted a fact's tuple, not the strings inside it."""
    import sys
    bare = imp.Row((), (), None)
    fact = ("EUR" * 100, "USD")
    assert imp._held(bare._replace(fact=fact)) - imp._held(bare) == \
        sys.getsizeof(fact) + sum(map(sys.getsizeof, fact)) - sys.getsizeof(None)


async def test_each_table_has_its_own_budget(monkeypatch):
    """The budget bounds what one table holds (the last one is freed before the next): two
    tables each under it both file, though together they are over it."""
    stripe = Stripe([_sub(i) for i in range(1, 6)], [_inv(i) for i in range(1, 6)])
    serve(monkeypatch, stripe)
    async with imp.vendor_client(frozenset({"api.stripe.com"})) as c:
        headers = await imp._stripe_auth(c, {"key": _ti.KEY})
        each = [sum(imp._held(r) for r in (await t.rows(c, headers, None))[0])
                for t in imp.VENDORS["stripe"].tables]
    monkeypatch.setattr(imp, "TABLE_BYTES", max(each))
    assert sum(each) > max(each)
    filed = []

    async def file_table(_uid, ds, _frame):
        filed.append(ds)
        return "new_version"
    store = _Held()
    await imp.refresh(store, _import_rec("stripe"), "t", file_table)
    assert filed == ["d1", "d2"] and store.end["state"] == "idle", store.end
