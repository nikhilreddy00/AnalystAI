"""SaaS imports (5.8c, ADR-0010 amendment): connect a vendor account with its key, get the latest
data on demand. The key is tested before it is saved (each table's endpoint read once, so a
missing permission is named), stored encrypted, and never sent back. A refresh runs as a task the
page polls; one at a time per import, and not more often than the vendor's read allowance takes
(memory/session_store.py: claim_verdict)."""
from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import io
import logging
from collections import Counter
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from agents.errors import IngestionError
from api.auth import UserProfile, get_current_user
from api.rate_limit import limiter
from api.routes.connectors import _file_writer, _shape
from connectors import csv_connector
from connectors import imports as imp
from connectors.base import _SCOPE, credential_scope, register_secrets
from connectors.csv_connector import reading_for
from memory.session_store import claim_verdict

router = APIRouter()
log = logging.getLogger(__name__)
KEY_TEST_S = 60   # a key's test answers within it, or is said too slow

MAX_IMPORTS = 5   # each refresh holds up to its row cap in memory (security review 1)
# The API's memory, sized from the host down (1b-3b-2-3b; tests/test_read_gate.py checks the sum).
# Measured in colima (the production image, a real Postgres, the api's cgroup: anon + shmem +
# kernel + sock sampled every 0.25 s; page cache is reclaimed first, so not counted;
# docs/proof/1b-3b-2-3b/rss.txt) and on the Mac (ratios.txt: getsizeof-based, any 64-bit CPython):
MiB = 2**20
API_IDLE = 397 * MiB          # the idle API, its reader forkserver included
UPLOAD_PEAK = 2326 * MiB      # over idle: 8 users' 95 MB CSVs at once (the busiest ordinary case;
                              # the distinct-values JSON first + 7 CSVs: +2,192 MiB)
FRAME_RATIO = 0.19            # a table's frame over its rows' held bytes (Stripe at ROW_CAP)
PARQUET_RATIO = 0.28          # the parquet waiting for the reader, held twice (buffer + copy), at
                              # no compression: the incompressible case (compressed: x0.024)
REFRESH_OVERHEAD = 112 * MiB  # a refresh beside its table (pages in flight, its state): Stripe's
                              # padded refresh +332 MiB - (invoices' rows 190 + frame 31 + 2 x 2)
ROW_BYTES_MAX = 2274          # the largest held row measured: Shopify's recorded orders
TABLE_HELD_MAX = 191 * MiB    # the largest table measured whole: Stripe invoices at ROW_CAP
# api's mem_limit 4,608 MiB (chosen 2026-12-15 against a 7 GiB host whose "1 GiB for the rest of
# the stack" 1b-3b-2-4 measured as too small: the host is now the sum of every service's limit,
# tests/test_read_gate.py), held with 20 % to spare. Each refresh's share:
# (4,608 / 1.2 - API_IDLE - UPLOAD_PEAK) / MAX_REFRESHES; TABLE_BYTES (connectors/imports.py) is
# that share over (1 + FRAME_RATIO + PARQUET_RATIO). MAX_REFRESHES = 2 is the most that keeps
# TABLE_BYTES above every ordinary table (3 needs a 5,632 MiB limit, 4 needs 6,656). Measured
# peaks, each under its share:
# one refresh at ROW_CAP +291 MiB (Stripe's metadata maximum +332), four at once +1,094 (274 each).
# Others wait their turn (P58-105). The limit assumes APP_ENV=production (development runs the
# worker in the API's process).
MAX_REFRESHES = 2
REFRESH_SHARE = 558 * MiB
# a waiting refresh re-stamps its claim this often: a claim reads interrupted only once its stamp is
# older than the deadline and margin (17 min), so a slow store or a busy loop has 16 min to spare
_BEAT_S = 60
_TOO_MANY_IMPORTS = "You have five imports, the most there can be: delete one to add another."
_BUSY = {
    "running": "A refresh is already running. It shows here when it ends.",
    "too_soon": "The data was updated less than 30 minutes ago. Try again a little later.",
    "too_many": "Three refreshes were tried in the last hour. Try again in an hour.",
}


class ImportKey(BaseModel):
    vendor: str = Field(max_length=32)
    key: str = Field(min_length=1, max_length=4096)        # Shopify: the app's client secret
    shop: str | None = Field(default=None, max_length=255)
    client_id: str | None = Field(default=None, max_length=255)


class Window(BaseModel):
    last_12_months: bool


def _secrets(body: ImportKey) -> dict:
    """The key's parts; a store's address as its one canonical host (red-team 6), or as typed
    when it isn't one (the key test then says so in words)."""
    out = {"key": body.key.strip()}
    if body.shop:
        try:
            out["shop"] = imp.shop_host(body.shop)
        except imp.ImportFailure:
            out["shop"] = body.shop.strip()
    if body.client_id:
        out["client_id"] = body.client_id.strip()
    return out


def _vendor(name: str) -> imp.Vendor:
    if name not in imp.VENDORS:
        raise HTTPException(status_code=404, detail="Unknown source.")
    return imp.VENDORS[name]


async def _tested(vendor: imp.Vendor, secrets: dict) -> tuple[str, bool]:
    """(account, test mode), or a 400 in our words. The key masks this request's own lines."""
    register_secrets(*imp.secret_values(secrets))
    try:
        vendor.check(secrets)
        async with asyncio.timeout(KEY_TEST_S), vendor.client(secrets) as client:
            return await vendor.test(client, secrets)
    except imp.ImportFailure as f:
        raise HTTPException(status_code=400, detail=imp.said(vendor.name, f.public())) from None
    except TimeoutError:   # the test runs in the request: bounded by a deadline of its own
        raise HTTPException(status_code=400, detail=imp.said(vendor.name, {"code": "slow_test"})) \
            from None
    except Exception:   # an answer we didn't foresee: logged, said, never a bare 500
        log.exception("import key test failed: %s", vendor.name)
        raise HTTPException(status_code=400, detail=imp.said(vendor.name, {"code": "unexpected"})) \
            from None


def _public(rec, request: Request) -> dict:
    now = dt.datetime.now(dt.timezone.utc)
    out = rec.public(now)
    out["label"] = imp.VENDORS[rec.vendor].label if rec.vendor in imp.VENDORS else rec.vendor
    # the vendor's own window, shorter than 12 months (Shopify's 60 days): the card says it
    out["window_days"] = imp.import_window(rec)   # this key's own (6b C3)
    out["tables"] = [{"name": t.name, "label": t.label, "dataset_id": rec.tables.get(t.name),
                      **out["status"].get(t.name, {}),
                      "said": imp.said_for(rec, out["status"][t.name]["error"])
                      if out["status"].get(t.name, {}).get("error") else None}
                     for t in imp.VENDORS[rec.vendor].tables]
    if out["interrupted"]:
        out["said"] = imp.said(rec.vendor, {"code": "interrupted"})
    out.pop("status")
    return out


def _file_table(store):
    async def file_table(uid: str, dataset_id: str, frame) -> str:
        """A table's frame to a version of its dataset: written as parquet; 'unchanged', with no
        read, when the latest holds these bytes as the current reader read them (1b-3d-3:
        hash-first, a gate turn and a child per table saved); else read back by the one reader
        (as an upload's bytes), then filed."""
        buf = io.BytesIO()
        frame.to_parquet(buf, index=False)
        content = buf.getvalue()
        digest = (await asyncio.to_thread(hashlib.sha256, content)).hexdigest()
        version = csv_connector.READER_VERSION   # read at the call: one rule, the reader's
        if await store.import_unchanged(uid, dataset_id, content_hash=digest,
                                        reader_version=version):
            return "unchanged"
        try:
            columns, rows = await _shape(content, ".parquet")
        except IngestionError as exc:   # our reader refused our own file: logged, never silent
            log.warning("import table refused by the reader: dataset %s: %s", dataset_id,
                        exc.detail)   # the reader's reason, no data (r2a review; never the frame)
            raise imp.ImportFailure("store") from None   # ours, never the vendor's (6b R1)
        placed = await store.add_import_version(uid, dataset_id, content_hash=digest,
                                                columns=[str(c) for c in columns], rows=rows,
                                                write_file=_file_writer(content, ".parquet", uid),
                                                reader_version=version)
        if placed is None:   # the dataset was deleted meanwhile
            log.warning("import table not filed: dataset %s is gone", dataset_id)
            raise imp.ImportFailure("store")
        return placed[1]
    return file_table


class _Slots:
    """This process's MAX_REFRESHES refresh slots, taken in turn (P58-105: a refresh past the cap
    waits, never a 503). A user holds at most half (one account never holds every slot); a free
    slot goes to the waiting user running fewest; among equals, a user not yet served (by
    arrival) before one served (by its last grant). So two accounts holding every slot never pass
    a third user who waits, and an account that has just run goes behind one that never has.
    Synchronous throughout: a grant is counted when made, never when its waiter wakes.
    ponytail: per process (the image runs one API worker: tests/test_rate_limits.py)."""

    def __init__(self, cap: int) -> None:
        self.cap, self.share = cap, max(1, cap // 2)
        self.running: Counter = Counter()
        self.granted: set[asyncio.Future] = set()
        self.waiting: list[tuple[str, asyncio.Future]] = []
        # per user while it waits or runs, then dropped: (0, arrival) until served, (1, last grant)
        self.turn: dict[str, tuple[int, int]] = {}
        self.clock = 0

    def _tick(self) -> int:
        self.clock += 1
        return self.clock

    def take(self, uid: str) -> asyncio.Future:
        """A future done when this waiter holds a slot (at once when one is free to it)."""
        fut = asyncio.get_running_loop().create_future()
        self.turn.setdefault(uid, (0, self._tick()))
        self.waiting.append((uid, fut))
        self._grant()
        return fut

    def done(self, uid: str, fut: asyncio.Future) -> None:
        """The waiter ended, however: its slot back if it held one, else out of the line. Once
        only: a second call changes nothing."""
        if fut in self.granted:
            self.granted.discard(fut)
            self.running[uid] -= 1
            if not self.running[uid]:
                del self.running[uid]
        else:
            self.waiting = [(u, f) for u, f in self.waiting if f is not fut]
        if uid not in self.running and all(u != uid for u, _ in self.waiting):
            self.turn.pop(uid, None)   # no key kept per user who ever refreshed
        self._grant()

    def _grant(self) -> None:
        while self.waiting and len(self.granted) < self.cap:
            ready = [(self.running[u], self.turn[u], i) for i, (u, _) in enumerate(self.waiting)
                     if self.running[u] < self.share]
            if not ready:
                return
            uid, fut = self.waiting.pop(min(ready)[2])
            self.running[uid] += 1
            self.granted.add(fut)
            self.turn[uid] = (1, self._tick())
            fut.set_result(None)


def _slots(app) -> _Slots:
    state = app.state.__dict__
    if "refresh_slots" not in state:   # made on the first refresh, with the cap then
        state["refresh_slots"] = _Slots(MAX_REFRESHES)
    return state["refresh_slots"]


async def _in_turn(store, slots: _Slots, import_id: str, uid: str, token: str) -> None:
    """The refresh once a slot is its: waiting, its claim re-stamped every _BEAT_S (never read as
    interrupted while it waits; the card says it waits), then stamped at its turn (its deadline
    starts there, the card stops saying it waits) and run on the row as it is then (a window
    changed while it waited is used; no key held while it waits). A row gone meanwhile (deleted,
    re-keyed) ends it, logged. Anything else that ends it before the refresh begins (a shutdown's
    cancel, the store failing) ends the claim as failed at once, never a "waiting" card for the
    deadline and margin; once begun, the refresh says its own end. Whatever ends it, its slot or
    its place in line is given back."""
    now = lambda: dt.datetime.now(dt.timezone.utc)   # noqa: E731
    fut, begun = slots.take(uid), False
    try:
        waited = not fut.done()
        fields: dict = {"progress": {"queued": True}}   # the first stamp says it waits
        while not fut.done():
            if not await store.save_refresh(import_id, token, started_at=now(), **fields):
                return log.info("queued refresh lost its row: %s", import_id)
            fields = {}
            await asyncio.wait({fut}, timeout=_BEAT_S)
        # the turn: its deadline starts here; a refresh that waited stops saying so
        if not await store.save_refresh(import_id, token, started_at=now(),
                                        **({"progress": {}} if waited else {})) \
                or (fresh := await store.get_import(import_id, uid)) is None:
            return log.info("queued refresh lost its row: %s", import_id)
        begun = True
        await imp.refresh(store, fresh, token, _file_table(store))
    except BaseException:
        if not begun:
            try:
                await store.save_refresh(import_id, token, state="failed")
            except Exception:
                log.exception("queued refresh's end not saved: %s", import_id)
        raise
    finally:
        slots.done(uid, fut)


def _start(request: Request, rec, token: str) -> None:
    """The refresh as a task of this process, kept referenced until it ends (an unreferenced
    task can be collected mid-run: red-team 7); its own credential scope (imports.refresh); its
    turn taken in the task, so a request never waits for a slot."""
    store = request.app.state.session_store
    tasks = request.app.state.__dict__.setdefault("import_tasks", set())
    scope = credential_scope()   # a fresh registry the task copies: never this request's
    # its table reads are the owner's background reads: they wait their turn, never refused as
    # busy (no one waits on a refresh to be told; it would read as "store failed")
    reading = reading_for.set((rec.user_id, False))
    try:
        task = asyncio.create_task(_in_turn(store, _slots(request.app), rec.id, rec.user_id, token),
                                   name=f"import-refresh:{rec.id}")
    finally:
        reading_for.reset(reading)
        _SCOPE.reset(scope)
    tasks.add(task)
    task.add_done_callback(tasks.discard)
    task.add_done_callback(_logged)


def _logged(task: asyncio.Task) -> None:
    """An exception that escaped the refresh: logged, never lost with the task."""
    if not task.cancelled() and task.exception():
        log.error("import refresh task ended with an error", exc_info=task.exception())


@router.post("", status_code=201)
@limiter.limit("10/minute")
async def create_import(request: Request, body: ImportKey,
                        current_user: UserProfile = Depends(get_current_user)) -> dict:
    vendor = _vendor(body.vendor)
    store = request.app.state.session_store
    if len(await store.list_imports(current_user.uid)) >= MAX_IMPORTS:
        raise HTTPException(status_code=409, detail=_TOO_MANY_IMPORTS)
    secrets = _secrets(body)
    account, test_mode = await _tested(vendor, secrets)
    # again after the key test (security review): two creates at once can't both pass the check
    # made before it. ponytail: a check, not a lock; a per-user lock if more than a create or
    # two at once ever matters (the route allows 10 a minute)
    if len(await store.list_imports(current_user.uid)) >= MAX_IMPORTS:
        raise HTTPException(status_code=409, detail=_TOO_MANY_IMPORTS)
    rec = await store.create_import(current_user.uid, vendor=vendor.name, account=account,
                                    test_mode=test_mode, secrets=secrets,
                                    tables={t.name: t.label for t in vendor.tables})
    token = imp.new_token()
    await store.claim_refresh(rec.id, current_user.uid, token, dt.datetime.now(dt.timezone.utc))
    _start(request, await store.get_import(rec.id, current_user.uid), token)
    return _public(await store.get_import(rec.id, current_user.uid), request)


@router.get("")
async def list_imports(request: Request,
                       current_user: UserProfile = Depends(get_current_user)) -> list[dict]:
    return [_public(r, request) for r in
            await request.app.state.session_store.list_imports(current_user.uid)]


async def _own(request: Request, import_id: str, uid: str):
    rec = await request.app.state.session_store.get_import(import_id, uid)
    if rec is None:
        raise HTTPException(status_code=404, detail="Import not found.")
    return rec


@router.get("/{import_id}")
async def get_import(import_id: str, request: Request,
                     current_user: UserProfile = Depends(get_current_user)) -> dict:
    return _public(await _own(request, import_id, current_user.uid), request)


@router.post("/{import_id}/refresh", status_code=202)
async def refresh_import(import_id: str, request: Request,
                         current_user: UserProfile = Depends(get_current_user)) -> dict:
    store = request.app.state.session_store
    rec = await _own(request, import_id, current_user.uid)
    # why this import can't refresh comes before the server's cap (a running one says "running")
    if (verdict := claim_verdict(rec, dt.datetime.now(dt.timezone.utc))) != "claimed":
        raise HTTPException(status_code=409, detail=_BUSY.get(verdict, "Try again later."))
    token = imp.new_token()
    verdict = await store.claim_refresh(import_id, current_user.uid, token,
                                        dt.datetime.now(dt.timezone.utc))
    if verdict != "claimed":
        raise HTTPException(status_code=409, detail=_BUSY.get(verdict, "Try again later."))
    _start(request, await store.get_import(import_id, current_user.uid), token)
    return _public(await store.get_import(import_id, current_user.uid), request)


@router.put("/{import_id}/key")
@limiter.limit("10/minute")
async def replace_key(import_id: str, request: Request, body: ImportKey,
                      current_user: UserProfile = Depends(get_current_user)) -> dict:
    rec = await _own(request, import_id, current_user.uid)
    if body.vendor != rec.vendor:
        raise HTTPException(status_code=400, detail="That key is for another source.")
    if rec.public(dt.datetime.now(dt.timezone.utc))["state"] == "refreshing":
        raise HTTPException(status_code=409, detail="A refresh is running with the current key. "
                            "Replace the key when it ends.")
    secrets = _secrets(body)
    account, test_mode = await _tested(imp.VENDORS[rec.vendor], secrets)
    await request.app.state.session_store.replace_import_key(
        import_id, current_user.uid, secrets=secrets, account=account, test_mode=test_mode)
    return _public(await _own(request, import_id, current_user.uid), request)


@router.put("/{import_id}/window")
async def set_window(import_id: str, body: Window, request: Request,
                     current_user: UserProfile = Depends(get_current_user)) -> dict:
    rec = await _own(request, import_id, current_user.uid)
    days = imp.import_window(rec)
    if days and body.last_12_months:   # 6b S9: a choice that changes nothing is never offered
        raise HTTPException(status_code=409, detail=f"{imp.VENDORS[rec.vendor].label} shares only "
                            f"the last {days} days of orders, so there is no 12-month choice.")
    since = imp.year_back() if body.last_12_months else None
    await request.app.state.session_store.set_import_window(import_id, current_user.uid, since)
    return _public(await _own(request, import_id, current_user.uid), request)


@router.delete("/{import_id}")
async def delete_import(import_id: str, request: Request, tables: bool = True,
                        current_user: UserProfile = Depends(get_current_user)) -> dict:
    if not await request.app.state.session_store.delete_import(import_id, current_user.uid,
                                                               with_tables=tables):
        raise HTTPException(status_code=404, detail="Import not found.")
    return {"deleted": import_id, "tables_deleted": tables}
