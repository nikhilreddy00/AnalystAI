"""SaaS imports (5.8c, ADR-0010 amendment): a vendor account's tables copied into dataset versions,
refreshed on demand. Our own small fetchers, never dlt: every request goes through the guarded
client (`public_client`, public addresses only) and a host list per vendor checked before it is
sent; only a cursor is read from an answer, never a URL to follow (the one exception, a Shopify
bulk result, is a host-checked URL registered as a secret).

Each table is typed by its catalog (the vendor's declared types, as its own CSV export shows them:
money in major units by the vendor's currency list, a moment in the export's zone), never by what
values look like (5.8b hardening, root cause 2), and becomes a frame through `QueryResult.frame`,
the one place values become a frame. A refresh files each table on its own: a table that fails,
times out or is interrupted keeps its last good copy and is said stale (GLOSSARY: Stale, Cut).
Every failure is one reason code from a fixed set, said in our words; a vendor's own text is never
shown or stored (it can echo the key)."""
from __future__ import annotations

import asyncio
import datetime as dt
import decimal
import json
import logging
import re
import sys
import uuid
from dataclasses import dataclass, field
from typing import Awaitable, Callable, Literal, NamedTuple

import httpx
import pandas as pd

from connectors.base import (_SCOPE, BodyTooLarge, HostNotFound, JsonTooLarge, RefusedHost,
                             bounded_json, capped_body,
                             credential_scope, cursor_problem,
                             public_client, register_secrets)
from connectors.sql_connector import QueryResult
from memory.session_store import REFRESH_DEADLINE_S, ImportRecord, _utc

log = logging.getLogger(__name__)

ROW_CAP = 100_000             # per table, newest kept; sized from measured seconds a page (WP3)
# the bytes one table's rows may hold (`_held`), read when a table is fetched: ROW_CAP bounds rows,
# never their text (Shopify's tags, a line's name), so a table past it fails in words, its last
# good copy kept (GLOSSARY: Refresh). Sized from the host (1b-3b-2-3b, api/routes/imports.py):
# a refresh's share of api's limit (558 MiB) over what its rows cost once built (x1.47: the frame
# and the parquet waiting for the reader), less what it holds beside them: (558 - 112) / 1.47,
# down to 16 MiB. Above every ordinary table: ROW_CAP x 2,274 B (Shopify's largest recorded row)
# x 1.25 = 271 MiB; Stripe invoices at ROW_CAP hold 191 MiB (docs/proof/1b-3b-2-3b/ratios.txt)
TABLE_BYTES = 288 * 2**20
PAGE_BYTES = 20 * 2**20       # one answer
RETRY_WAIT_S = 20             # a 429's wait when it names none (neither vendor sends Retry-After)
SERVER_WAIT_S = 1             # before a 5xx's one retry ("most are transient": Shopify; 6b S7)
_TRANSIENT = frozenset({500, 502, 503, 504})


# ── Failures, in our words ─────────────────────────────────────────────────────────────────────

REASONS = {
    "bad_key": "{vendor} rejected the key: was it deleted or rotated? Replace the key to continue.",
    "key_unreadable": "This server can't read the saved {vendor} key (its encryption key "
                      "changed). Replace the key to continue.",
    "permission": "The key can't read {what}. Give it Read access to {what} and try again.",
    "rate_limited": "{vendor} asked us to slow down. Try again in a few minutes.",
    "vendor_down": "{vendor} didn't answer properly ({what}). Try again later.",
    "network": "Couldn't reach {vendor} from this server. Check its internet connection.",
    "deadline": "{vendor} was too slow: the refresh stopped after "
                f"{REFRESH_DEADLINE_S // 60} minutes. Try again later.",
    "interrupted": "The refresh was interrupted (the server restarted).",
    "schema": "{vendor}'s answer is missing {what}, so this table wasn't updated.",
    # a cursor that doesn't move on: the vendor's bug, never copies kept (P58-75)
    "repeated_page": "{vendor} sent the same page twice, so this table wasn't updated. Try "
                     "again later.",
    "too_large": "One of {vendor}'s answers was larger than this server reads.",
    # a table's rows past TABLE_BYTES: refused whole, never cut silently (1b-3b-2-3)
    "too_large_table": "{vendor}'s {what} hold more than this server imports at once, so this "
                       "table wasn't updated; the last good copy is kept.",
    "host": "{vendor} pointed us at another server, which isn't allowed.",
    "unexpected": "Something went wrong reading {vendor}.",
    # the vendor answered; this server couldn't file the copy (6b S6): ours, never the vendor's
    "store": "This server couldn't save the {vendor} table; the last good copy is kept. Try "
             "again later.",
    "slow_test": "{vendor} didn't answer the key's test within a minute. Try again in a moment.",
    # the key's form, before any request (Stripe)
    "live_secret_key": "That's a live secret key, which can also move money. Create a restricted "
                       "key with Read access instead (Stripe Dashboard → Developers → API keys → "
                       "Create restricted key) and paste that. We recommend read-only.",
    "not_a_key": "That doesn't look like a {vendor} key. Paste a restricted key (rk_live_… or "
                 "rk_test_…).",
}
ACCOUNT_WIDE = {"bad_key", "network", "rate_limited", "host"}   # the next table would fail too


class ImportFailure(Exception):
    """A refresh or key test that failed, as a reason code (REASONS) and a `what` from our own
    vocabulary (a table's or a permission's name, an HTTP status), never the vendor's text."""

    def __init__(self, code: str, what: str = "") -> None:
        super().__init__(code)
        self.code, self.what = code, what

    def public(self) -> dict:
        return {"code": self.code, "what": self.what}


_DEFAULT = object()


def said(vendor: str, error: dict, window=_DEFAULT, *, on_12_months: bool = False) -> str:
    """A stored failure in words, with the last good copy's fate (Q1: kept, said). `window`:
    the import's own (import_window); unknown, the vendor's default. An import's own failure is
    said through `said_for`, which knows whether it is already on the last 12 months."""
    label = VENDORS[vendor].label if vendor in VENDORS else vendor
    words = REASONS.get(error.get("code"), REASONS["unexpected"])
    if window is _DEFAULT:
        window = VENDORS[vendor].window_days if vendor in VENDORS else None
    # (6b S9/C3: no choice with a window of the vendor's own, nor once it is chosen: 1b-3b-2-3)
    if error.get("code") in ("deadline", "too_large_table") and not window and not on_12_months:
        words += " Or import the last 12 months only."
    return words.format(vendor=label, what=error.get("what") or "")


def said_for(rec, error: dict) -> str:
    """THE words of one of an import's own failures (the card and every run's table state)."""
    return said(rec.vendor, error, import_window(rec), on_12_months=bool(rec.window_from))


def table_state(rec, name: str, now: dt.datetime) -> dict:
    """THE state of one import table, for the dataset and every run that reads it (P58-51: the
    card said it, the analysis never heard): stale (its last refresh failed, timed out or was
    interrupted: the copy is the last good one), cut (only rows from `cut` on: the row limit),
    empty (the vendor had no rows at the last refresh: the copy is an earlier one). With its
    words: each said on every answer."""
    s = rec.status.get(name) or {}
    label = VENDORS[rec.vendor].label if rec.vendor in VENDORS else rec.vendor
    # stale: the copy is older than the last refresh's start, from the data's own time; never
    # from `error`, which a new key clears (6a review M1: one field held two meanings). A refresh
    # still running says nothing yet: its tables are the last good copies, as they were.
    running = rec.state == "refreshing" and not rec.interrupted(now)
    stale = bool(s.get("as_of") and rec.started_at and (
        bool(s.get("error")) if running   # mid-refresh: a table still holding its last failure
        else dt.datetime.fromisoformat(s["as_of"]) < _utc(rec.started_at)))
    error = s.get("error") or ({"code": "interrupted"} if rec.interrupted(now) else None)
    empty, cut = s.get("filed") == "empty" and not stale, s.get("cut_from")
    notes = []
    if stale:
        why = f"{said_for(rec, error)} " if error else ""
        notes.append(f"Stale: this {label} table's last refresh didn't bring a new copy. {why}This "
                     "is the last good copy, not today's data.")
    if empty:
        notes.append(f"Empty at the source: the last {label} refresh found no rows for this table, "
                     f"so this is an earlier copy of rows {label} may no longer hold.")
    cut_by = (s.get("cut_by") or "row_limit") if cut else None   # (an old status: the limit)
    days = import_window(rec)
    if cut_by == "vendor_window" and days:   # (a vendor gone since: the generic words, R9)
        notes.append(f"Cut: {label} shares only the last {days} days of orders, so orders "
                     f"before {cut} are not all in this data.")
    elif cut_by == "vendor_window":
        notes.append(f"Cut: only rows from {cut} on are in this data.")
    elif cut:
        notes.append(f"Cut: only rows from {cut} on were imported (the import's row limit); "
                     "earlier rows are not in this data.")
    if s.get("note"):   # what the table couldn't say in its rows (Table.note)
        notes.append(s["note"])
    return {"stale": stale, "cut": cut, "cut_by": cut_by, "empty": empty, "notes": notes}


async def dataset_state(store, dataset_id: str, user_id: str) -> dict | None:
    """table_state of the import table that is this dataset, or None (not an import's)."""
    now = dt.datetime.now(dt.timezone.utc)
    for rec in await store.list_imports(user_id):   # five per user at most (P58-55)
        name = next((t for t, d in rec.tables.items() if d == dataset_id), None)
        if name is not None:
            return table_state(rec, name, now)
    return None


# ── The vendor's own client ────────────────────────────────────────────────────────────────────

def vendor_client(hosts: frozenset[str]) -> httpx.AsyncClient:
    """`public_client` (public addresses, no redirects, no proxies) and the vendor's host list,
    checked before each request is sent: a page, a retry or a bulk download alike (red-team 6:
    the rule in one place, never an `if` per fetcher)."""
    client = public_client(timeout=60)

    async def only_the_vendors(request: httpx.Request) -> None:
        if request.url.scheme != "https" or request.url.host not in hosts:
            raise ImportFailure("host")
    client.event_hooks["request"] = [only_the_vendors]
    return client


async def get_json(client: httpx.AsyncClient, url: str, *, what: str, method: str = "GET",
                   **kw) -> dict:
    """One answer as JSON, its failure as a reason code."""
    body = await fetch(client, url, what=what, method=method, **kw)
    try:   # a page's values counted as they are built (U22: 20 MB of `{}` is ~400 MB)
        got = bounded_json(count_separators=True)(   # in process until 1b's child
            body.decode(json.detect_encoding(body), "surrogatepass"))
    except JsonTooLarge:
        raise ImportFailure("too_large") from None
    except (ValueError, RecursionError):   # not JSON, not in its encodings, nested past depth
        raise ImportFailure("vendor_down", "not JSON") from None
    if not isinstance(got, dict):   # every answer read is an object (silent-failure hunt 4)
        raise ImportFailure("vendor_down", "not JSON")
    return got


async def fetch(client: httpx.AsyncClient, url: str, *, what: str, method: str,
                cap: int = PAGE_BYTES, **kw) -> bytes:
    """One answer's body (at most `cap` bytes), its failure as a reason code. A 429 is waited out
    once (its Retry-After if any, else RETRY_WAIT_S), a 5xx asked once more after SERVER_WAIT_S
    (6b S7), never when the vendor says not to retry."""
    for attempt in (1, 2):
        try:
            async with client.stream(method, url, **kw) as r:
                again = attempt == 1 and r.headers.get("stripe-should-retry") != "false"
                if r.status_code == 429:
                    if not again:
                        break
                    wait = r.headers.get("retry-after", "")
                    await asyncio.sleep(min(float(wait) if wait.isdigit() else RETRY_WAIT_S, 60))
                    continue
                if r.status_code in _TRANSIENT and again:
                    await asyncio.sleep(SERVER_WAIT_S)
                    continue
                if r.status_code == 401:
                    raise ImportFailure("bad_key")
                if r.status_code == 403:
                    raise ImportFailure("permission", what)
                if r.status_code != 200:
                    raise ImportFailure("vendor_down", f"HTTP {r.status_code}")
                return await capped_body(r, cap)
        except ImportFailure:
            raise
        except HostNotFound:   # a name that doesn't resolve: the network, never the host rule
            raise ImportFailure("network") from None   # (connection matrix: said as "another server")
        except RefusedHost:
            raise ImportFailure("host") from None
        except BodyTooLarge:
            raise ImportFailure("too_large") from None
        except httpx.TimeoutException:   # reached, but slow: the vendor, this table only (m3)
            raise ImportFailure("vendor_down", "a timeout") from None
        except (httpx.TransportError, ValueError) as exc:   # ValueError: capped_body's refusals
            raise ImportFailure("network" if isinstance(exc, httpx.TransportError)
                                else "vendor_down", type(exc).__name__) from None
    raise ImportFailure("rate_limited")


# ── Typing: the vendor's declared types, as its export shows them ─────────────────────────────

def need(record: dict, *path: str):
    """A field the catalog declares: missing is a schema failure naming it (red-team 10: never
    a blank column). A present null is a blank."""
    value = record
    for key in path:
        if not isinstance(value, dict) or key not in value:
            raise ImportFailure("schema", ".".join(path))
        value = value[key]
    return value


def instant(unix: int | None) -> dt.datetime | None:
    """A Unix time as Stripe's exports write it: the UTC wall time, to the minute
    (`2026-11-23 15:17`: a second's difference never makes the import and the export differ)."""
    return None if unix is None else dt.datetime.fromtimestamp(
        unix - unix % 60, dt.timezone.utc).replace(tzinfo=None)


@dataclass(frozen=True)
class Column:
    name: str
    get: Callable[[dict], object]     # the record → its typed value (raises ImportFailure)
    first: bool = False   # an order's own field: on its first line, blank on the rest (Shopify's
    #                       export layout; red-team 2: a total on every line multiplied it)


class Cut(NamedTuple):
    """A table holding only rows from `from_` on, and why (6b, P58-62: its own field): the
    import's row limit, or the vendor's own window (Shopify's 60 days of orders)."""
    from_: str
    by: Literal["row_limit", "vendor_window"]


def _by_limit(day: str | None) -> Cut | None:
    return Cut(day, "row_limit") if day else None


class Row(NamedTuple):
    """One record as a table keeps it (1b-3b-2-3): its sort key, its columns' values and what its
    note reads; the vendor's object is dropped as its page is read (Shopify: as its order's lines
    and refunds are)."""
    key: tuple
    values: tuple
    fact: object = None


def _held(row: Row) -> int:
    """A row's bytes as held: its tuples and each value's own (a shared None or small int is
    counted each time: over, never under)."""
    size = sys.getsizeof
    fact = row.fact if isinstance(row.fact, tuple) else ()
    return (size(row) + size(row.key) + sum(map(size, row.key)) + size(row.values)
            + sum(map(size, row.values)) + size(row.fact) + sum(map(size, fact)))


@dataclass
class Table:
    name: str                          # stable key (imports.tables)
    label: str                         # the dataset's name: "Stripe · Subscriptions"
    what: str                          # the permission it needs, in the vendor's words
    columns: list[Column]
    # (client, headers, window, project, charge) → (each kept record through `project`, its cut);
    # `charge(bytes)`: what else the fetch holds for the table (Stripe's product names)
    fetch: Callable[..., Awaitable[tuple[list, Cut | None]]]
    key: Callable[[dict], tuple] = lambda r: ()   # a full sort key: equal data, equal bytes
    # what the table can't say in its rows (6a M2: items it couldn't value), said by table_state:
    # `note` reads each row's `fact`, taken from its record as it arrives
    fact: Callable[[dict], object] | None = None
    note: Callable[[list], str | None] | None = None

    def row(self, record: dict) -> Row:
        """THE projection: a record becomes its row here and nowhere else."""
        return Row(self.key(record),
                   tuple(None if c.first and not record["first"] else c.get(record)
                         for c in self.columns),
                   self.fact(record) if self.fact else None)

    async def rows(self, client, headers: dict, window: str | None) -> tuple[list[Row], Cut | None]:
        """The table's rows, each projected as its page arrives, under TABLE_BYTES (read now):
        past it the table fails "too_large_table", never a cut."""
        budget, held = TABLE_BYTES, 0

        def charge(nbytes: int) -> None:
            nonlocal held
            held += nbytes
            if held > budget:
                raise ImportFailure("too_large_table", self.what)

        def project(record: dict) -> Row:
            row = self.row(record)
            charge(_held(row))
            return row
        return await self.fetch(client, headers, window, project, charge)

    def frame(self, rows: list[Row]) -> pd.DataFrame:
        """The table as its export reads: typed by the catalog, through QueryResult.frame."""
        return QueryResult(columns=[c.name for c in self.columns],
                           rows=[r.values for r in sorted(rows, key=lambda r: r.key)],
                           truncated=False).frame()

    def notes(self, rows: list[Row]) -> str | None:
        return self.note([r.fact for r in rows]) if self.note else None


@dataclass
class Vendor:
    name: str
    label: str
    hosts: Callable[[dict], frozenset[str]]
    check: Callable[[dict], None]                       # the key's form, before any request
    test: Callable[..., Awaitable[tuple[str, bool]]]    # (account name, test mode)
    auth: Callable[..., Awaitable[dict]]                # request headers (a minted token too)
    tables: list[Table] = field(default_factory=list)
    limit: str = ""   # what the vendor itself withholds, said in the README's source list
    # the days the vendor shares a key by default (no 12-month choice); a key may hold more, said
    # by `window` from its own auth answer and recorded by each refresh (6b C3: import_window)
    window_days: int | None = None
    window: Callable[[dict], int | None] = lambda headers: None

    def client(self, secrets: dict) -> httpx.AsyncClient:
        return vendor_client(self.hosts(secrets))


VENDORS: dict[str, Vendor] = {}


_NOT_SECRET = {"shop"}   # a store's address names it, it opens nothing


def secret_values(secrets: dict) -> list[str]:
    """Each credential part of a stored key, registered one by one (red-team 7: a JSON of parts
    registered whole masked none)."""
    return [v for k, v in secrets.items() if k not in _NOT_SECRET and isinstance(v, str) and v]


# ── The refresh ────────────────────────────────────────────────────────────────────────────────

FileTable = Callable[[str, str, pd.DataFrame], Awaitable[str]]   # (user, dataset, frame) → status


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def import_window(rec) -> int | None:
    """THE days this import's key may read (6b C3): what its last refresh recorded from the key
    itself, else the vendor's default (before any refresh). None: no window of its own."""
    seen = [s["window_days"] for s in (rec.status or {}).values() if "window_days" in s]
    if seen:
        return seen[0]
    return VENDORS[rec.vendor].window_days if rec.vendor in VENDORS else None


def year_back() -> str:
    """The first day of "the last 12 months", by the UTC day (`_since` reads it as UTC midnight):
    the one rule for the route that turns it on and each refresh that moves it."""
    return (_now().date() - dt.timedelta(days=365)).isoformat()


async def refresh(store, rec: ImportRecord, token: str, file_table: FileTable) -> None:
    """Fetch every table of `rec` and file each whole one as a new version. Runs as a task
    holding the row (`token`) under its own credential scope: the key masks its own lines only,
    and everything is caught and logged inside it (red-team 7)."""
    scope = credential_scope()
    vendor = VENDORS[rec.vendor]
    status: dict = {t: dict(s) for t, s in rec.status.items()}
    done: set[str] = set()
    started = _now()
    lost = False

    def fail(tables, error: ImportFailure) -> None:
        for t in tables:   # the last good copy's time and rows kept; never its filing (type review)
            old = {k: v for k, v in status.get(t, {}).items() if k != "filed"}
            status[t] = {**old, "error": error.public(), "failed_at": _now().isoformat()}

    async def save(**fields) -> None:
        """A write while the refresh holds the row; once it doesn't (the import deleted, a new
        key, taken over as interrupted) the refresh stops: no request, no filing (audit 1). The
        store failing is ours, said so, never the vendor's nor its slowness (6b R1)."""
        try:
            ours = await store.save_refresh(rec.id, token, **fields)
        except Exception:   # (a driver's TimeoutError too: it isn't the refresh's deadline)
            log.exception("import refresh not saved: %s", rec.vendor)
            raise ImportFailure("store") from None
        if not ours:
            raise _Lost

    try:
        if not rec.secrets:   # this server can't read the saved key (6b L1): never asked with none
            raise ImportFailure("key_unreadable")
        register_secrets(*secret_values(rec.secrets))
        # the one window there is, "the last 12 months", from this refresh's day: a date stored
        # once would hold two years a year on (senior audit m2); stored, so the card says it
        window = year_back() if rec.window_from else None
        if window and window != rec.window_from:
            await store.set_import_window(rec.id, rec.user_id, window)
        async with asyncio.timeout(REFRESH_DEADLINE_S):
            async with vendor.client(rec.secrets) as client:
                await save(progress={"table": 1, "of": len(vendor.tables), "rows": 0,
                                     "name": vendor.tables[0].label,
                                     "started_at": started.isoformat()})
                headers = await vendor.auth(client, rec.secrets)
                days = vendor.window(headers)   # this key's own window, recorded (6b C3)
                for i, table in enumerate(vendor.tables, 1):
                    # the last table's rows and frame, freed before this one is fetched (1b-3b-2-3:
                    # two tables were held at once), whether it filed or failed
                    rows = frame = None
                    progress = {"table": i, "of": len(vendor.tables), "name": table.label,
                                "rows": 0, "started_at": started.isoformat()}
                    await save(progress=progress)
                    try:
                        rows, cut = await table.rows(client, headers, window)
                        frame = table.frame(rows)
                        # read before filing: a note that fails never leaves a filed copy
                        # called failed and stale (6b R7)
                        note = table.notes(rows)
                        rows = None   # the frame holds the values now
                        await save(progress={**progress, "rows": len(frame)})   # still ours?
                        filed = await _filed(file_table, rec, table, frame)
                        status[table.name] = {"as_of": _now().isoformat(), "rows": len(frame),
                                              "cut_from": cut and cut.from_,
                                              "cut_by": cut and cut.by, "filed": filed, "error": None,
                                              "note": note, "window_days": days}
                    except ImportFailure as f:
                        fail([table.name], f)
                        if f.code in ACCOUNT_WIDE:
                            fail([t.name for t in vendor.tables[i:]], f)
                            break
                    except (_Lost, asyncio.CancelledError, TimeoutError):
                        raise
                    except Exception:   # this table only: the next one still gets its refresh
                        log.exception("import table failed: %s %s", rec.vendor, table.name)
                        fail([table.name], ImportFailure("unexpected"))
                    done.add(table.name)
                    await save(status=status)
    except _Lost:   # the row is someone else's now: nothing of ours to write
        lost = True
    except ImportFailure as f:   # the key test or the token mint
        fail([t.name for t in vendor.tables if t.name not in done], f)
    except TimeoutError:
        fail([t.name for t in vendor.tables if t.name not in done], ImportFailure("deadline"))
    except asyncio.CancelledError:   # a graceful shutdown: said, the last good copies kept
        fail([t.name for t in vendor.tables if t.name not in done], ImportFailure("interrupted"))
        await _end(store, rec, token, status)
        raise
    except Exception:
        log.exception("import refresh failed: %s", rec.vendor)
        fail([t.name for t in vendor.tables if t.name not in done], ImportFailure("unexpected"))
    finally:
        if not lost and not asyncio.current_task().cancelling():
            await _end(store, rec, token, status)
        _SCOPE.reset(scope)


async def _filed(file_table: FileTable, rec: ImportRecord, table: Table,
                 frame: pd.DataFrame) -> str:
    """The table filed as a new version ("empty": none to file). This server's failure to file it
    (a full disk, the store) is said as ours, never as the vendor's (6b S6), and logged."""
    if not len(frame):
        return "empty"
    try:
        return await file_table(rec.user_id, rec.tables[table.name], frame)
    except (ImportFailure, _Lost):   # (a cancellation is no Exception: it passes as it is)
        raise
    except Exception:
        log.exception("import table not filed: %s %s", rec.vendor, table.name)
        raise ImportFailure("store") from None


class _Lost(Exception):
    """The refresh no longer holds its import's row."""


async def _end(store, rec: ImportRecord, token: str, status: dict) -> None:
    """The refresh's last write. If it fails (the store down) the row reads as interrupted at
    its deadline; the failure is logged, never lost with the task (silent-failure hunt 1)."""
    ok = all(not s.get("error") for s in status.values()) and set(status) >= set(rec.tables)
    try:
        await store.save_refresh(rec.id, token, status=status, state="idle" if ok else "failed",
                                 now=_now())
    except Exception:
        log.exception("import refresh's end not saved: %s", rec.vendor)


def new_token() -> str:
    return uuid.uuid4().hex


# ── Stripe ─────────────────────────────────────────────────────────────────────────────────────
# Docs: docs/research/2026-11-22-5.8c-sources.md §2. Amounts are in a currency's smallest unit;
# Stripe's own currency list says which have none (zero-decimal) and which three. The special
# cases (ISK, HUF, TWD, UGX) are settled from a test-mode recording (research correction 2).

STRIPE_API = "https://api.stripe.com/v1"
STRIPE_VERSION = "2024-06-20"   # pinned: an account's default version changes field shapes
_ZERO_DECIMAL = frozenset("BIF CLP DJF GNF JPY KMF KRW MGA PYG RWF UGX VND VUV XAF XOF XPF".split())
_THREE_DECIMAL = frozenset("BHD JOD KWD OMR TND".split())


def stripe_money(amount: int | str | None, currency: str | None) -> decimal.Decimal | None:
    """Minor units as the major amount Stripe's exports show (500 JPY is 500; 1999 USD is
    19.99; 1000 KWD thousandths is 1.000); a `unit_amount_decimal` string read exactly
    ("1234.5" USD is 12.345)."""
    if amount is None:
        return None
    code = (currency or "").upper()
    places = 0 if code in _ZERO_DECIMAL else 3 if code in _THREE_DECIMAL else 2
    return decimal.Decimal(amount).scaleb(-places)


def _stripe_check(secrets: dict) -> None:
    key = secrets.get("key", "")
    if key.startswith("sk_live_"):
        raise ImportFailure("live_secret_key")
    if not key.startswith(("rk_live_", "rk_test_", "sk_test_")):
        raise ImportFailure("not_a_key")


async def _stripe_auth(client, secrets: dict) -> dict:
    return {"Authorization": f"Bearer {secrets['key']}", "Stripe-Version": STRIPE_VERSION}


async def _stripe_list(client, headers: dict, path: str, *, what: str, params: dict,
                       take: Callable[[dict], Awaitable[int]],
                       keep: Callable[[dict], bool] = lambda o: True,
                       cap: int | None = None) -> tuple[dict | None, bool]:
    """A Stripe list, newest first, page by page on `starting_after` (only the cursor is read).
    Each kept object goes to `take` as its page arrives, which keeps what its table needs and
    says how many rows that made (1b-3b-2-3: the objects themselves are never held). Stops at
    `cap` objects kept or rows taken (ROW_CAP, read when called): (the last object kept, cut)."""
    cap = ROW_CAP if cap is None else cap
    kept = taken = 0
    last, after, seen = None, None, set()
    while True:
        page = await get_json(client, f"{STRIPE_API}{path}", what=what, headers=headers,
                              params={**params, "limit": 100,
                                      **({"starting_after": after} if after else {})})
        data = need(page, "data")
        # a page sent again is refused as it arrives, before its rows count toward the cap (a
        # repeat on the page crossing ROW_CAP was filed "cut" with its copies: PR #40 review)
        if data:
            problem = cursor_problem(seen, need(data[-1], "id"))
            if problem == "missing":   # Stripe's answer lacks it, never "the same page twice"
                raise ImportFailure("schema", "id")
            if problem == "repeated":
                raise ImportFailure("repeated_page", "starting_after")
        for o in data:
            if keep(o):
                last, kept = o, kept + 1
                taken += await take(o)
                if kept >= cap or taken >= cap:
                    return last, True
        if not need(page, "has_more"):
            return last, False
        if not data:   # "more follow" with nothing to page from: never the list's end (m5)
            raise ImportFailure("vendor_down", "an empty page")
        after = data[-1]["id"]   # new: checked on arrival


def _since(window_from: str | None) -> int | None:
    return int(dt.datetime.fromisoformat(window_from).replace(
        tzinfo=dt.timezone.utc).timestamp()) if window_from else None


def _cut_date(last: dict | None, cut: bool) -> str | None:
    """The first day a cut table still holds (newest first: the last object kept)."""
    return instant(last["created"]).date().isoformat() if cut and last else None


# Each list request a table makes, read by its fetch and by the key test alike: the test sends the
# very request the table will (recorded session: the test read /subscriptions bare, the table
# expands the customer, which needs Customers too, and only the refresh found it)
_STRIPE_FIRST = {
    "subscriptions": ("/subscriptions", "Subscriptions and Customers",
                      {"status": "all", "expand[]": "data.customer"}),
    "products": ("/products", "Products", {}),
    "invoices": ("/invoices", "Invoices", {}),
}


async def _stripe_subscriptions(client, headers, window_from, project,
                                charge) -> tuple[list, Cut | None]:
    """One row per subscription item, as Stripe's own export (a subscription with two prices is
    two rows), every status (the API's default leaves canceled ones out: churn would read 0), the
    product by its name (the export's Product: its id is too deep to expand, so one product list,
    read first so each item becomes its row as it arrives). A window keeps subscriptions in force
    at some time inside it, whenever they started (red-team 1). The cap is on rows, and on
    subscriptions too (review)."""
    since = _since(window_from)
    names: dict = {}

    async def name(p: dict) -> int:   # a product: its name only, never the object, budgeted
        names[p["id"]] = p.get("name")
        charge(sys.getsizeof(p["id"]) + sys.getsizeof(names[p["id"]]))
        return 0
    path, what, params = _STRIPE_FIRST["products"]
    # every product's name, bounded by the budget, never by ROW_CAP: a product past it left its
    # items' Product blank, said nowhere (1b-3b-2-3 review)
    await _stripe_list(client, headers, path, what=what, params=params, take=name,
                       cap=sys.maxsize)
    rows: list = []
    # a price billed in another currency than its own: that currency's amount, from the price's
    # currency_options (not returned by default; too deep to expand from the list: research)
    # ponytail: one request per such price, in sequence; a bounded gather if accounts with many
    # multi-currency prices show it near the deadline
    options: dict[str, dict | None] = {}

    async def item(s: dict, it: dict) -> int:
        r = {"sub": s, "item": it, "names": names}
        price = _ITEM(r, "price")
        if s.get("currency") not in (None, price.get("currency")):
            if price["id"] not in options:
                try:
                    got = await get_json(client, f"{STRIPE_API}/prices/{price['id']}",
                                         what="Prices", headers=headers,
                                         params={"expand[]": "currency_options"})
                    options[price["id"]] = got.get("currency_options") or {}
                except ImportFailure as f:   # the key test doesn't ask for Prices (review #3):
                    if f.code != "permission":   # only this item's amount is unknown, said
                        raise
                    options[price["id"]] = None
            r["options"] = options[price["id"]]
        rows.append(project(r))
        return 1

    async def sub(s: dict) -> int:
        left, before = ROW_CAP - len(rows), len(rows)
        if need(s, "items", "has_more"):   # more than the embedded items: page them
            await _stripe_list(client, headers, "/subscription_items", what="Subscriptions",
                               params={"subscription": s["id"]}, take=lambda it: item(s, it),
                               cap=left)
        else:   # only the items under the cap are valued (no price asked for a dropped one)
            for it in need(s, "items", "data")[:left]:
                await item(s, it)
        return len(rows) - before
    path, what, params = _STRIPE_FIRST["subscriptions"]
    last, cut = await _stripe_list(
        client, headers, path, what=what, params=params, take=sub,
        keep=lambda s: since is None or s.get("ended_at") is None or s["ended_at"] >= since)
    return rows, _by_limit(_cut_date(last, cut))


def item_money(r: dict) -> tuple[str | None, decimal.Decimal | None]:
    """THE money of one subscription item: (the currency it bills in, its price per interval).
    The subscription's own currency (a multi-currency price bills in it: 6a review M2); the
    amount from that currency's option, else the price's own when it is in that currency. Allow
    list: a per-unit price only; tiered or with no amount in that currency: None, said by the
    table's note, never read as 0."""
    price = _ITEM(r, "price")
    cur = r["sub"].get("currency") or price.get("currency")
    src = price if price.get("currency") == cur else (r.get("options") or {}).get(cur) or {}
    if price.get("billing_scheme", "per_unit") != "per_unit":
        return cur, None
    amount = src.get("unit_amount")
    return cur, stripe_money(amount if amount is not None else src.get("unit_amount_decimal"), cur)


def _item_fact(r: dict) -> tuple[bool, bool]:
    """What `_unvalued` reads of one item: (no amount, its price's options unreadable)."""
    return item_money(r)[1] is None, "options" in r and r["options"] is None


def _unvalued(facts: list[tuple[bool, bool]]) -> str | None:
    n = sum(1 for unvalued, _ in facts if unvalued)
    if not n:
        return None
    why = ("the key can't read Prices (give it Read access to Prices), so a price in another "
           "currency than the subscription's has no amount" if any(
               unreadable for _, unreadable in facts)
           else "tiered, or with no amount in the subscription's currency")
    return (f"{n:,} subscription item{'s' * (n != 1)} {'have' if n != 1 else 'has'} a price this "
            f"import can't value ({why}): Amount is blank there, so MRR leaves them out.")


def _customer(sub: dict, key: str):
    c = sub.get("customer")
    return c.get(key) if isinstance(c, dict) else (c if key == "id" else None)


def _percent_off(sub: dict):
    d = sub.get("discount")
    return (d or {}).get("coupon", {}).get("percent_off") if isinstance(d, dict) else None


def _coupon(sub: dict):
    d = sub.get("discount")
    return (d or {}).get("coupon", {}).get("id") if isinstance(d, dict) else None


_SUB = lambda r, *p: need(r["sub"], *p)    # noqa: E731
_ITEM = lambda r, *p: need(r["item"], *p)  # noqa: E731
_RECURRING = lambda r: _ITEM(r, "price", "recurring") or {}   # noqa: E731

# Stripe's Subscriptions export (Billing → Subscriptions → Export, all columns), its own names and
# order (tests/fixtures/imports/stripe/export_subscriptions.csv); its people (Customer Name,
# Customer Description) left out, and Percent Off added: the export names a coupon only by its id,
# so MRR read from it can't take the discount off.
STRIPE_SUBSCRIPTIONS = Table(
    name="subscriptions", label="Stripe · Subscriptions", what="Subscriptions",
    fetch=_stripe_subscriptions,
    key=lambda r: (r["sub"]["id"], r["item"]["id"]),
    fact=_item_fact, note=_unvalued,
    columns=[
        Column("id", lambda r: _SUB(r, "id")),
        Column("Customer ID", lambda r: _customer(r["sub"], "id")),
        Column("Customer Email", lambda r: _customer(r["sub"], "email")),
        Column("Plan", lambda r: _ITEM(r, "price", "id")),
        Column("Product", lambda r: r["names"].get(_ITEM(r, "price", "product"))),
        Column("Product ID", lambda r: _ITEM(r, "price", "product")),
        Column("Quantity", lambda r: _ITEM(r, "quantity")),
        Column("Currency", lambda r: item_money(r)[0]),
        Column("Cancellation Reason",
               lambda r: (r["sub"].get("cancellation_details") or {}).get("reason")),
        Column("Cancellation Feedback",
               lambda r: (r["sub"].get("cancellation_details") or {}).get("feedback")),
        Column("Interval", lambda r: _RECURRING(r).get("interval")),
        Column("Amount", lambda r: item_money(r)[1]),
        Column("Status", lambda r: _SUB(r, "status")),
        Column("Created (UTC)", lambda r: instant(_SUB(r, "created"))),
        Column("Start Date (UTC)", lambda r: instant(_SUB(r, "start_date"))),
        Column("Current Period Start (UTC)",
               lambda r: instant(r["item"].get("current_period_start")
                                 or r["sub"].get("current_period_start"))),
        Column("Current Period End (UTC)",
               lambda r: instant(r["item"].get("current_period_end")
                                 or r["sub"].get("current_period_end"))),
        Column("Trial Start (UTC)", lambda r: instant(_SUB(r, "trial_start"))),
        Column("Trial End (UTC)", lambda r: instant(_SUB(r, "trial_end"))),
        Column("Coupon", lambda r: _coupon(r["sub"])),
        Column("Canceled At (UTC)", lambda r: instant(_SUB(r, "canceled_at"))),
        Column("Cancel At Period End", lambda r: _SUB(r, "cancel_at_period_end")),
        Column("Ended At (UTC)", lambda r: instant(_SUB(r, "ended_at"))),
        Column("Percent Off", lambda r: _percent_off(r["sub"])),
    ])


async def _stripe_invoices(client, headers, window_from, project,
                           _charge) -> tuple[list, Cut | None]:
    """One row per invoice, as Stripe's Invoices export: its totals are the invoice's own, so no
    line is fetched (an invoice's lines past the embedded handful never leave a total short)."""
    since = _since(window_from)
    path, what, params = _STRIPE_FIRST["invoices"]
    rows: list = []

    async def invoice(i: dict) -> int:
        rows.append(project(i))
        return 1
    last, cut = await _stripe_list(
        client, headers, path, what=what, take=invoice,
        params={**params, **({"created[gte]": since} if since else {})})
    return rows, _by_limit(_cut_date(last, cut))


def _inv_money(i: dict, field_name: str):
    return stripe_money(need(i, field_name), need(i, "currency"))


def _transition(i: dict, key: str):
    return instant((i.get("status_transitions") or {}).get(key))


# Stripe's Invoices export (Billing → Invoices → Export, all columns): the columns it fills, its
# names and order (tests/fixtures/imports/stripe/export_invoices.csv); the customer's name and
# address left out.
STRIPE_INVOICES = Table(
    name="invoices", label="Stripe · Invoices", what="Invoices",
    fetch=_stripe_invoices,
    key=lambda i: (i["id"],),
    columns=[
        Column("id", lambda i: need(i, "id")),
        Column("Amount Due", lambda i: _inv_money(i, "amount_due")),
        Column("Billing", lambda i: need(i, "collection_method")),
        Column("Charge", lambda i: i.get("charge")),
        Column("Currency", lambda i: need(i, "currency")),
        Column("Customer", lambda i: need(i, "customer")),
        Column("Date (UTC)", lambda i: instant(need(i, "created"))),
        Column("Due Date (UTC)", lambda i: instant(i.get("due_date"))),
        Column("Ending Balance", lambda i: _inv_money(i, "ending_balance")),
        Column("Number", lambda i: need(i, "number")),
        Column("Paid", lambda i: need(i, "status") == "paid"),
        Column("Paid At (UTC)", lambda i: _transition(i, "paid_at")),
        Column("Finalized At (UTC)", lambda i: _transition(i, "finalized_at")),
        Column("Period Start (UTC)", lambda i: instant(need(i, "period_start"))),
        Column("Period End (UTC)", lambda i: instant(need(i, "period_end"))),
        Column("Starting Balance", lambda i: _inv_money(i, "starting_balance")),
        Column("Subscription", lambda i: i.get("subscription")),
        Column("Subtotal", lambda i: _inv_money(i, "subtotal")),
        Column("Total Discount Amount",
               lambda i: stripe_money(sum(d.get("amount", 0) for d in
                                          i.get("total_discount_amounts") or []),
                                      need(i, "currency"))),
        Column("Total", lambda i: _inv_money(i, "total")),
        Column("Customer Email", lambda i: i.get("customer_email")),
        Column("Amount Paid", lambda i: _inv_money(i, "amount_paid")),
        Column("Status", lambda i: need(i, "status")),
    ])


async def _stripe_test(client, secrets: dict) -> tuple[str, bool]:
    """Each table's endpoint read once (a missing permission named), then the account's name
    if the key may read it. Test or live from Stripe's answer, never from the key's prefix."""
    headers = await _stripe_auth(client, secrets)
    live = None
    for path, what, params in _STRIPE_FIRST.values():
        page = await get_json(client, f"{STRIPE_API}{path}", what=what, headers=headers,
                              params={**params, "limit": 1})
        if need(page, "data") and "livemode" in page["data"][0]:
            live = bool(page["data"][0]["livemode"])
    name = "Stripe account"
    try:
        acct = await get_json(client, f"{STRIPE_API}/account", what="Account", headers=headers)
        name = (acct.get("settings") or {}).get("dashboard", {}).get("display_name") or \
            (acct.get("business_profile") or {}).get("name") or name
    except ImportFailure as f:
        if f.code != "permission":   # a key that can't read the account is fine
            raise
    if live is None:   # an account with no objects yet: Stripe's own key forms say the mode
        live = secrets["key"].startswith("rk_live_")
    return name, not live


VENDORS["stripe"] = Vendor(
    name="stripe", label="Stripe", hosts=lambda s: frozenset({"api.stripe.com"}),
    check=_stripe_check, test=_stripe_test, auth=_stripe_auth,
    tables=[STRIPE_SUBSCRIPTIONS, STRIPE_INVOICES])


# ── Shopify ────────────────────────────────────────────────────────────────────────────────────
# Docs: research §3; recorded on a development store 2026-11-23. A merchant-owned Dev Dashboard
# app: its client id and secret mint a 24 h token (client credentials) at every refresh, never
# stored. Orders are paged with plain GraphQL queries, never a Bulk Operation (recording session: a
# Dev Dashboard app must switch bulk queries on, and the switch lapses after 31 days without one:
# a monthly Get latest data would fail for a reason no shop owner could see), so no file host and
# no signed URL. `read_orders` reaches the last 60 days only (`read_all_orders` couldn't be granted
# to a Dev Dashboard app), which keeps a small shop's pages few; Shopify's throttle is waited out
# inside the refresh's deadline. Orders need Shopify's protected customer data access (Level 1).
# No customer's name, email or address is asked for.

SHOPIFY_API = "2026-10"   # served to 2027-10; moved on with 90 days left (a test says when)
ORDERS_PAGE, LINES_PAGE = 25, 50   # a page's requested cost stays under Shopify's 1,000
SHOPIFY_DAYS = 60   # what `read_orders` shares (shopify.dev access scopes)
THROTTLE_WAIT_S, THROTTLE_TRIES = 2.0, 30   # about a minute of Shopify's throttle, then said
_SHOP = re.compile(r"[a-z0-9][a-z0-9-]*")

REASONS.update({
    "bad_shop": "That isn't a Shopify store address. Use the store's …myshopify.com address "
                "(Shopify admin → Settings → Domains), not a custom domain.",
    "protected_data": "Shopify won't share orders with the app yet. In the Dev Dashboard open the "
                      "app → Settings → Protected customer data access, select Level 1 "
                      "(reason: Analytics), save, and release the app.",
})


def shop_host(pasted: str) -> str:
    """A store's …myshopify.com host from what people paste: `mystore`, `MyStore.myshopify.com`,
    `https://mystore.myshopify.com/admin`, `admin.shopify.com/store/mystore` (red-team 6: one
    rule, read at save and at every refresh). A custom domain is refused: its host is the
    user's to name, the API's never."""
    text = pasted.strip().lower()
    text = re.sub(r"^[a-z]+://", "", text).split("?")[0]
    if m := re.fullmatch(r"admin\.shopify\.com/store/([^/]+)(?:/.*)?", text):
        name = m.group(1)
    else:   # a custom domain keeps its dots, which no store name has
        name = text.split("/")[0].removesuffix(".myshopify.com")
    if not _SHOP.fullmatch(name) or len(name) > 60:
        raise ImportFailure("bad_shop")
    return f"{name}.myshopify.com"


def _shopify_window(headers: dict) -> int | None:
    """THE rule: 60 days, unless the token holds read_all_orders (its own scope, the mint's
    answer). The cut and every reader of the window ask it (6b C3)."""
    return None if "read_all_orders" in headers.get("_scopes", ()) else SHOPIFY_DAYS


def _shopify_check(secrets: dict) -> None:
    shop_host(secrets.get("shop", ""))
    if not secrets.get("client_id") or not secrets.get("key"):
        raise ImportFailure("not_a_key")


async def _shopify_auth(client, secrets: dict) -> dict:
    """A fresh token for this refresh (client credentials), registered as a secret at once."""
    try:
        body = await get_json(client, f"https://{shop_host(secrets['shop'])}/admin/oauth/access_token",
                              what="the app", method="POST",
                              data={"grant_type": "client_credentials",
                                    "client_id": secrets["client_id"],
                                    "client_secret": secrets["key"]})
    except ImportFailure as f:
        if f.code in ("permission", "vendor_down") and f.what in ("the app", "HTTP 400"):
            raise ImportFailure("bad_key") from None
        raise
    token = body.get("access_token")
    if not isinstance(token, str) or not token:
        raise ImportFailure("bad_key")
    register_secrets(token)
    # (the `_` keys stay ours, never sent: the store, and what the token may read, 6b R6)
    scopes = body.get("scope") if isinstance(body.get("scope"), str) else ""
    return {"X-Shopify-Access-Token": token, "_shop": shop_host(secrets["shop"]),
            "_scopes": frozenset(s.strip() for s in scopes.split(",") if s.strip())}


async def _gql(client, headers: dict, query: str, what: str, **variables) -> dict:
    """A GraphQL answer's data. Its errors arrive inside a 200: each said as a reason code; a
    throttle is waited out (the refresh's deadline bounds the waiting)."""
    shop = headers["_shop"]
    retried = False
    for _ in range(THROTTLE_TRIES):   # bounded on its own too (security review: a key test runs
        got = await get_json(          # in the request, under no refresh's deadline)
            client, f"https://{shop}/admin/api/{SHOPIFY_API}/graphql.json", what=what,
            method="POST", headers={k: v for k, v in headers.items() if not k.startswith("_")},
            json={"query": query, "variables": variables})
        codes = [(e.get("extensions") or {}).get("code") for e in got.get("errors") or []]
        if codes == ["INTERNAL_SERVER_ERROR"] and not retried:   # a 500 in a 200: once more (S7)
            retried = True
            await asyncio.sleep(SERVER_WAIT_S)
            continue
        if codes != ["THROTTLED"]:
            break
        await asyncio.sleep(THROTTLE_WAIT_S)
    else:
        raise ImportFailure("rate_limited")
    for e in got.get("errors") or []:
        ext = e.get("extensions") or {}
        if ext.get("code") == "ACCESS_DENIED":
            raise ImportFailure("protected_data" if "protected-customer-data"
                                in str(ext.get("documentation", "")) else "permission", what)
        raise ImportFailure("vendor_down", "GraphQL")
    if not isinstance(got.get("data"), dict):
        raise ImportFailure("schema", "data")
    return got["data"]


_MONEY = "{ shopMoney { amount } }"
_LINE = ("id name sku quantity vendor requiresShipping taxable unfulfilledQuantity "
         f"originalUnitPriceSet {_MONEY} totalDiscountSet {_MONEY}")
_ORDERS = f"""query($after: String, $q: String) {{
  orders(first: {ORDERS_PAGE}, after: $after, query: $q, sortKey: CREATED_AT, reverse: true) {{
    pageInfo {{ hasNextPage endCursor }}
    edges {{ node {{
      id name createdAt cancelledAt test currencyCode presentmentCurrencyCode displayFinancialStatus
      displayFulfillmentStatus subtotalPriceSet {_MONEY} totalShippingPriceSet {_MONEY}
      totalTaxSet {_MONEY} totalPriceSet {_MONEY} totalDiscountsSet {_MONEY}
      totalRefundedSet {_MONEY} totalOutstandingSet {_MONEY}
      discountCodes tags sourceName retailLocation {{ name }} refunds {{ id }}
      lineItems(first: {LINES_PAGE}) {{ pageInfo {{ hasNextPage endCursor }}
                                         edges {{ node {{ {_LINE} }} }} }} }} }} }} }}"""
_MORE_LINES = f"""query($id: ID!, $after: String) {{ order(id: $id) {{
  lineItems(first: {LINES_PAGE}, after: $after) {{ pageInfo {{ hasNextPage endCursor }}
                                                  edges {{ node {{ {_LINE} }} }} }} }} }}"""


# A refund's lines (6b S3: net sales takes off what a line returned, never the refund's shipping
# or tax; Shopify's finances report), asked only for an order with a refund (its ids come with
# the order). Money or not (S16): a return with nothing paid back is a reversal all the same.
_REFUND_LINES = f"""query($id: ID!, $after: String) {{ refund(id: $id) {{
  refundLineItems(first: {LINES_PAGE}, after: $after) {{ pageInfo {{ hasNextPage endCursor }}
    edges {{ node {{ lineItem {{ id }} subtotalSet {_MONEY} }} }} }} }} }}"""


async def _refunded(client, headers, order: dict) -> dict[str, decimal.Decimal]:
    """{line id: its refunded subtotal}, every refund and every page of its lines."""
    # ponytail: one request per refund, in sequence (N+1); nest refundLineItems in the orders
    # query (paged on hasNextPage) when a shop's refunds bring a refresh near its deadline
    out: dict[str, decimal.Decimal] = {}
    for refund in need(order, "refunds") or []:
        after, seen = None, set()
        while True:
            page = need(await _gql(client, headers, _REFUND_LINES, "Orders",
                                   id=need(refund, "id"), after=after), "refund", "refundLineItems")
            nxt = _arrive(page, seen)   # before its lines count: a re-sent page counts twice
            for edge in need(page, "edges"):
                node = need(edge, "node")
                line = need(node, "lineItem", "id")
                out[line] = out.get(line, decimal.Decimal(0)) + (_amount(node, "subtotalSet") or 0)
            if nxt is None:
                break
            after = nxt
    return out


def _arrive(page: dict, seen: set) -> str | None:
    """THE arrival rule for every Shopify page (P58-75; PR #40 review round 2: written by hand
    into 2 of the 5 loops, a refund's last page sent again counted twice): a page's cursor, when
    it has one or more is promised, must be new, checked before any of its rows are used. The
    next page's cursor, or None when this page is the last."""
    more = need(page, "pageInfo", "hasNextPage")
    end = need(page, "pageInfo", "endCursor")
    if more or end is not None:
        end = _cursor(end, seen)
    return end if more else None


def _cursor(end: object, seen: set) -> str:
    """A Shopify page's endCursor through the one rule, worded: missing → `schema` (Shopify's
    answer lacks it), repeated → `repeated_page` (the same page sent twice)."""
    if problem := cursor_problem(seen, end):
        raise ImportFailure("schema" if problem == "missing" else "repeated_page",
                            "pageInfo.endCursor")
    return end   # text: the rule said so


async def _shopify_orders(client, headers, window_from, project,
                          _charge) -> tuple[list, Cut | None]:
    """Every order's lines, newest order first, as the Orders export lays them out (one row a
    line; the order's own fields on its first line only: red-team 2, a total on every line
    multiplied it). Paged on Shopify's cursors (only the cursor is read from an answer); an
    order's lines past the first page paged on their own (never the first page only). Each line
    goes through `project` once its order's lines and refunds are read (1b-3b-2-3)."""
    shop = need(await _gql(client, headers, "{ shop { ianaTimezone createdAt } }", "Orders"),
                "shop")
    tz = need(shop, "ianaTimezone")
    # Shopify shares an app without read_all_orders only "orders created within the last 60
    # days" (access scopes): a shop older than that is cut by it, in its own zone (6b S4), from
    # the first whole day inside the window (R6: the edge's own day is only partly there); a
    # younger shop, or a token holding read_all_orders (its own scope), is whole
    from zoneinfo import ZoneInfo
    edge = _now() - dt.timedelta(days=SHOPIFY_DAYS)
    first = edge.astimezone(ZoneInfo(tz)).date() + dt.timedelta(days=1)
    window = Cut(first.isoformat(), "vendor_window") \
        if dt.datetime.fromisoformat(need(shop, "createdAt")) < edge \
        and _shopify_window(headers) else None
    rows, after, seen = [], None, set()
    while True:
        page = need(await _gql(client, headers, _ORDERS, "Orders", after=after,
                               q=f"created_at:>={window_from}" if window_from else None),
                    "orders")
        nxt = _arrive(page, seen)   # before its orders count toward the cap (PR #40 review)
        for edge in need(page, "edges"):
            o = need(edge, "node")
            lines, moved = need(o, "lineItems"), set()
            more = _arrive(lines, moved)
            own = [need(e, "node") for e in need(lines, "edges")]
            # never past the rows the table has left: an order's lines are held until projected
            while more is not None and len(own) < ROW_CAP - len(rows):
                lines = need(await _gql(client, headers, _MORE_LINES, "Orders", id=o["id"],
                                        after=more), "order", "lineItems")
                more = _arrive(lines, moved)
                own += [need(e, "node") for e in need(lines, "edges")]
            refunded = await _refunded(client, headers, o)
            # ponytail: the cap can slice its last order mid-lines (needs 100k lines); cut at the
            # order boundary and say the next day if a shop that size appears (Phase 6 note)
            rows += [project({"order": o, "line": ln, "first": i == 0, "i": i, "tz": tz,
                              "refunded": refunded.get(need(ln, "id"), decimal.Decimal(0))})
                     for i, ln in enumerate(own[:ROW_CAP - len(rows)])]
            if len(rows) >= ROW_CAP:   # newest kept; the first day kept said, as the rows say it
                return rows, Cut(_local({"tz": tz}, o["createdAt"]).date()
                                 .isoformat(), "row_limit")   # (in the shop's zone: S8)
        if nxt is None:
            return rows, window
        after = nxt


def _local(r: dict, iso: str | None) -> dt.datetime | None:
    """A moment as the export writes it: the shop's own zone, with its offset."""
    if not iso:
        return None
    from zoneinfo import ZoneInfo
    return dt.datetime.fromisoformat(iso).astimezone(ZoneInfo(r["tz"]))


def _amount(obj: dict, field_name: str) -> decimal.Decimal | None:
    value = need(obj, field_name, "shopMoney", "amount")
    return None if value is None else decimal.Decimal(value)


_O = lambda r, *p: need(r["order"], *p)   # noqa: E731
_L = lambda r, *p: need(r["line"], *p)    # noqa: E731


def _paid_in(r: dict) -> tuple | None:
    """What `_converted` reads of one line: (paid in, the shop's currency) on an order's first
    line, only for orders the figures read (6b C7)."""
    if r["first"] and not need(r["order"], "test") and not need(r["order"], "cancelledAt"):
        return need(r["order"], "presentmentCurrencyCode"), need(r["order"], "currencyCode")
    return None


def _converted(facts: list[tuple | None]) -> str | None:
    """6b D1: money is the shop's currency, as every Shopify report (shopMoney, converted when
    Shopify charged the order); how many orders a customer paid in another currency, said."""
    paid = [(p, s) for p, s in filter(None, facts) if p and p != s]
    if not paid:
        return None
    n = len(paid)
    it = "them" if n != 1 else "it"
    return (f"{n} order{'s were' if n != 1 else ' was'} paid in another currency "
            f"({', '.join(sorted({p for p, _ in paid}))}); Shopify converted {it} to the shop's "
            f"currency ({', '.join(sorted({s for _, s in paid}))}) when it charged {it}, as its "
            "own reports do.")


def _fulfillment(r: dict) -> str | None:
    """As the export writes it. 2026-10 says FULFILLMENT_NOT_REQUIRED for an order with nothing
    left to fulfil (cancelled, or refunded before fulfilment); it "previously returned UNFULFILLED"
    and the export still writes `unfulfilled` (shopify.dev changelog 2026-07-03)."""
    got = _O(r, "displayFulfillmentStatus")
    return "unfulfilled" if got == "FULFILLMENT_NOT_REQUIRED" else (got or "").lower() or None

# Shopify's Orders export (Orders → Export → All orders, CSV), its names and order
# (tests/fixtures/imports/shopify/export_orders.csv); no customer's email, name or address, and
# Test added (the export has no test column: a test order reads as a sale there). Outstanding
# Balance is left out: the export's isn't the API's (a cancelled order's 110 against 0), and no
# answer reads it.
SHOPIFY_ORDERS = Table(
    name="orders", label="Shopify · Orders", what="Orders",
    fetch=_shopify_orders, fact=_paid_in, note=_converted,
    # newest first, as exported: an order made in the same second as another after it by its
    # id, which only grows (the first oracle run: #1005 before #1006)
    key=lambda r: (-dt.datetime.fromisoformat(r["order"]["createdAt"]).timestamp(),
                   -int(r["order"]["id"].rsplit("/", 1)[1]), r["i"]),
    columns=[
        Column("Name", lambda r: _O(r, "name")),
        Column("Financial Status",
               lambda r: (_O(r, "displayFinancialStatus") or "").lower() or None, first=True),
        Column("Fulfillment Status", _fulfillment, first=True),
        Column("Currency", lambda r: _O(r, "currencyCode"), first=True),
        Column("Subtotal", lambda r: _amount(r["order"], "subtotalPriceSet"), first=True),
        Column("Shipping", lambda r: _amount(r["order"], "totalShippingPriceSet"), first=True),
        Column("Taxes", lambda r: _amount(r["order"], "totalTaxSet"), first=True),
        Column("Total", lambda r: _amount(r["order"], "totalPriceSet"), first=True),
        Column("Discount Code", lambda r: ", ".join(_O(r, "discountCodes")) or None, first=True),
        Column("Discount Amount", lambda r: _amount(r["order"], "totalDiscountsSet"), first=True),
        Column("Created at", lambda r: _local(r, _O(r, "createdAt"))),
        Column("Lineitem quantity", lambda r: _L(r, "quantity")),
        Column("Lineitem name", lambda r: _L(r, "name")),
        Column("Lineitem price", lambda r: _amount(r["line"], "originalUnitPriceSet")),
        Column("Lineitem sku", lambda r: _L(r, "sku")),
        Column("Lineitem requires shipping", lambda r: _L(r, "requiresShipping")),
        Column("Lineitem taxable", lambda r: _L(r, "taxable")),
        Column("Lineitem fulfillment status",
               lambda r: "pending" if _L(r, "unfulfilledQuantity") or _O(r, "cancelledAt")
               else "fulfilled"),
        Column("Cancelled at", lambda r: _local(r, _O(r, "cancelledAt")), first=True),
        Column("Refunded Amount", lambda r: _amount(r["order"], "totalRefundedSet"), first=True),
        Column("Vendor", lambda r: _L(r, "vendor") or None),
        Column("Location", lambda r: (_O(r, "retailLocation") or {}).get("name"), first=True),
        Column("Id", lambda r: int(_O(r, "id").rsplit("/", 1)[1]), first=True),
        Column("Tags", lambda r: ", ".join(_O(r, "tags")) or None, first=True),
        Column("Source", lambda r: _O(r, "sourceName"), first=True),
        Column("Lineitem discount", lambda r: _amount(r["line"], "totalDiscountSet")),
        Column("Test", lambda r: _O(r, "test"), first=True),
        # not in the export: each line's refunded subtotal (net sales takes it off, 6b S3)
        Column("Lineitem refunded", lambda r: r["refunded"]),
    ])


async def _shopify_test(client, secrets: dict) -> tuple[str, bool]:
    """A token minted, then the very first request the table sends; a development store is
    test data (Shopify's own plan flag)."""
    headers = await _shopify_auth(client, secrets)
    data = await _gql(client, headers, """{ shop { name plan { partnerDevelopment } }
        orders(first: 1) { edges { node { id } } } }""", "Orders")
    return need(data, "shop", "name"), bool(need(data, "shop", "plan", "partnerDevelopment"))


VENDORS["shopify"] = Vendor(
    name="shopify", label="Shopify",
    hosts=lambda s: frozenset({shop_host(s.get("shop", ""))}),
    check=_shopify_check, test=_shopify_test, auth=_shopify_auth, tables=[SHOPIFY_ORDERS],
    limit=f"orders of the last {SHOPIFY_DAYS} days (Shopify's own limit for an app without "
          "`read_all_orders`)", window_days=SHOPIFY_DAYS, window=_shopify_window)
