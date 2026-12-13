"""SaaS imports (5.8c, ADR-0010 amendment): connect a vendor account with its key, get the latest
data on demand. The key is tested before it is saved (each table's endpoint read once, so a
missing permission is named), stored encrypted, and never sent back. A refresh runs as a task the
page polls; one at a time per import, and not more often than the vendor's read allowance takes
(memory/session_store.py: claim_verdict)."""
from __future__ import annotations

import asyncio
import datetime as dt
import io
import logging
from collections import Counter
from typing import Callable

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from agents.errors import IngestionError
from api.auth import UserProfile, get_current_user
from api.rate_limit import limiter
from api.routes.connectors import readable_file
from connectors import imports as imp
from connectors.base import _SCOPE, credential_scope, register_secrets
from connectors.csv_connector import reading_for
from memory.session_store import claim_verdict

router = APIRouter()
log = logging.getLogger(__name__)
KEY_TEST_S = 60   # a key's test answers within it, or is said too slow

MAX_IMPORTS = 5   # each refresh holds up to its row cap in memory (security review 1)
# the refreshes one API process runs at once (P58-55): each holds up to ROW_CAP rows a table
# while it waits for the reader. ponytail: unmeasured; 1b-3b-2 sizes it by one refresh's peak RSS
# at ROW_CAP in colima, with the api container's mem_limit
MAX_REFRESHES = 4
_FULL = "The server is running as many refreshes as it can. Try again in a minute."
_YOURS = "Your other imports are refreshing now. Try again when one of them ends."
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
    out["window_days"] = days = imp.import_window(rec)   # this key's own (6b C3)
    out["tables"] = [{"name": t.name, "label": t.label, "dataset_id": rec.tables.get(t.name),
                      **out["status"].get(t.name, {}),
                      "said": imp.said(rec.vendor, out["status"][t.name]["error"], days)
                      if out["status"].get(t.name, {}).get("error") else None}
                     for t in imp.VENDORS[rec.vendor].tables]
    if out["interrupted"]:
        out["said"] = imp.said(rec.vendor, {"code": "interrupted"})
    out.pop("status")
    return out


def _file_table(store):
    async def file_table(uid: str, dataset_id: str, frame) -> str:
        """A table's frame to a version of its dataset: written as parquet, read back by the one
        reader (as an upload's bytes), 'unchanged' when equal to the latest."""
        buf = io.BytesIO()
        frame.to_parquet(buf, index=False)
        try:
            digest, (columns, rows), write_file = await readable_file(buf.getvalue(), ".parquet",
                                                                      uid)
        except IngestionError as exc:   # our reader refused our own file: logged, never silent
            log.warning("import table refused by the reader: dataset %s: %s", dataset_id,
                        exc.detail)   # the reader's reason, no data (r2a review; never the frame)
            raise imp.ImportFailure("store") from None   # ours, never the vendor's (6b R1)
        placed = await store.add_import_version(uid, dataset_id, content_hash=digest,
                                                columns=[str(c) for c in columns],
                                                rows=rows, write_file=write_file)
        if placed is None:   # the dataset was deleted meanwhile
            log.warning("import table not filed: dataset %s is gone", dataset_id)
            raise imp.ImportFailure("store")
        return placed[1]
    return file_table


async def _slot(request: Request, uid: str) -> Callable[[], None]:
    """One of this process's MAX_REFRESHES refresh slots, at most half of them a user's (one
    account never holds every slot: 1b-3b-1 security review), or a 503 to try again. Taken
    before the store changes anything (a refused refresh keeps its claim, a refused create makes
    no import); returns its release (once only): the caller's if it fails before `_start`, else
    the task's when it ends. Open (P58-105, the user's call 2026-12-13): two accounts can hold
    every slot, up to REFRESH_DEADLINE_S each, and others get the 503 meanwhile; 1b-3b-2 queues
    refreshes for a slot instead (the claim's deadline from the slot) with the measured cap."""
    state = request.app.state.__dict__
    if "refresh_slots" not in state:
        state["refresh_slots"], state["refresh_users"] = (asyncio.BoundedSemaphore(MAX_REFRESHES),
                                                          Counter())
    slots, users = state["refresh_slots"], state["refresh_users"]
    if users[uid] >= max(1, MAX_REFRESHES // 2):
        raise HTTPException(status_code=503, detail=_YOURS, headers={"Retry-After": "60"})
    if slots.locked():
        raise HTTPException(status_code=503, detail=_FULL, headers={"Retry-After": "60"})
    await slots.acquire()   # free: returns without yielding, so no other request takes it first
    users[uid] += 1
    held = [True]

    def release() -> None:
        if held:
            held.pop()
            users[uid] -= 1
            if not users[uid]:
                del users[uid]   # no key kept per user who ever refreshed
            slots.release()
    return release


def _start(request: Request, rec, token: str, release: Callable[[], None]) -> None:
    """The refresh as a task of this process, kept referenced until it ends (an unreferenced
    task can be collected mid-run: red-team 7); its own credential scope (imports.refresh);
    its slot given back when it ends."""
    store = request.app.state.session_store
    tasks = request.app.state.__dict__.setdefault("import_tasks", set())
    scope = credential_scope()   # a fresh registry the task copies: never this request's
    # its table reads are the owner's background reads: they wait their turn, never refused as
    # busy (no one waits on a refresh to be told; it would read as "store failed")
    reading = reading_for.set((rec.user_id, False))
    try:
        task = asyncio.create_task(imp.refresh(store, rec, token, _file_table(store)))
    finally:
        reading_for.reset(reading)
        _SCOPE.reset(scope)
    tasks.add(task)
    task.add_done_callback(lambda _: release())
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
    # after the key test: a slow or refused key never holds a slot
    release = await _slot(request, current_user.uid)
    try:
        rec = await store.create_import(current_user.uid, vendor=vendor.name, account=account,
                                        test_mode=test_mode, secrets=secrets,
                                        tables={t.name: t.label for t in vendor.tables})
        token = imp.new_token()
        await store.claim_refresh(rec.id, current_user.uid, token,
                                  dt.datetime.now(dt.timezone.utc))
        _start(request, await store.get_import(rec.id, current_user.uid), token, release)
    except BaseException:
        release()
        raise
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
    release = await _slot(request, current_user.uid)
    try:
        token = imp.new_token()
        verdict = await store.claim_refresh(import_id, current_user.uid, token,
                                            dt.datetime.now(dt.timezone.utc))
        if verdict != "claimed":
            raise HTTPException(status_code=409, detail=_BUSY.get(verdict, "Try again later."))
        _start(request, await store.get_import(import_id, current_user.uid), token, release)
    except BaseException:
        release()
        raise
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
