"""
PostgreSQL-backed session store: analysis threads (sessions), pinned charts, and (Phase 5.6b)
datasets with their versions. In-memory twin for development and tests, same contract.

Threads: only `create` inserts a row (POST /chat); `save` updates a live row and is a no-op on a
deleted one, so a late write from a worker can never bring a deleted thread back. Deleting is a
tombstone (`deleted_at`): the thread is hidden at once, and `memory/retention.py` purges every
store once its runs have stopped.

Datasets (ADR-0007): an upload is a version (content hash) of a dataset. Same bytes → the same
version (no new file). Same name and the same columns → a new version of that dataset. Otherwise
a new dataset. Live sources (SQL, Sheets, API) are one dataset per connection, with no versions.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from sqlalchemy import (Boolean, Column, DateTime, Integer, String, Text, UniqueConstraint, delete,
                        select, text, update)
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from orchestrator.state import AnalysisSession, ConnectorConfig, SessionSummary
from memory.session_data import delete_session_files


_SECRET_FIELDS = ("connection_string", "service_account_json", "auth_value")
_ENC_PREFIX = "enc:"


async def schema_lock(conn) -> None:
    """Postgres: one process at a time creates or alters the tables. The API and a worker
    starting together on a fresh database both ran CREATE TABLE IF NOT EXISTS, and one died
    on a duplicate type (Phase 5.7 live run). Released with the transaction."""
    if conn.dialect.name == "postgresql":
        await conn.execute(text("SELECT pg_advisory_xact_lock(hashtext('analystai-schema'))"))


def _fernet():
    from cryptography.fernet import Fernet
    from api.config import settings
    return Fernet(settings.encryption_key.encode())


def _enc_config(cfg: ConnectorConfig) -> ConnectorConfig:
    f = _fernet()
    return cfg.model_copy(update={
        k: _ENC_PREFIX + f.encrypt(v.encode()).decode()
        for k in _SECRET_FIELDS if (v := getattr(cfg, k))
    })


def _decrypt(stored: str, what: str) -> str | None:
    """THE read of a saved secret (`enc:…`), or None when this server can't read it (its
    ENCRYPTION_KEY changed since it was saved; 6b L1, which first fixed one of four sites). Each
    reader keeps its record listed and loaded and decides what an unreadable field does (never
    used); logged by kind, never a value. ponytail: no rotation; add an old key (MultiFernet)
    when an operator must rotate ENCRYPTION_KEY without users re-entering keys."""
    from cryptography.fernet import InvalidToken
    try:
        return _fernet().decrypt(stored[len(_ENC_PREFIX):].encode()).decode()
    except InvalidToken:
        logging.getLogger(__name__).warning("a saved %s can't be read with this server's "
                                            "ENCRYPTION_KEY; kept as stored, never used", what)
        return None


def still_encrypted(cfg: ConnectorConfig | None) -> bool:
    """A saved connection this server can't read (`_decrypt`): never used to connect."""
    return bool(cfg) and any((v := getattr(cfg, k)) and v.startswith(_ENC_PREFIX)
                             for k in _SECRET_FIELDS)


def _dec_config(cfg: ConnectorConfig) -> ConnectorConfig:
    for k in _SECRET_FIELDS:
        v = getattr(cfg, k)
        # rows written before encryption stay readable; one this key can't read stays as stored
        if v and v.startswith(_ENC_PREFIX) and (plain := _decrypt(v, "connection")) is not None:
            setattr(cfg, k, plain)
    return cfg


def _dump(session: AnalysisSession) -> str:
    """Serialize with connector secrets and the PII guard's values Fernet-encrypted (never
    plaintext at rest: `prior_pii` holds every personal value of the thread's earlier data)."""
    update: dict = {}
    if session.connector_config is not None:
        update["connector_config"] = _enc_config(session.connector_config)
    if session.prior_pii:
        update["prior_pii"] = [_ENC_PREFIX + _fernet().encrypt(
            json.dumps(session.prior_pii).encode()).decode()]
    return (session.model_copy(update=update) if update else session).model_dump_json()


def _load(data: str) -> AnalysisSession:
    s = AnalysisSession.model_validate_json(data)
    if s.connector_config is not None:
        _dec_config(s.connector_config)
    if len(s.prior_pii) == 1 and s.prior_pii[0].startswith(_ENC_PREFIX):
        # unreadable: kept as stored, so the thread is never continued unguarded (chat route)
        if (plain := _decrypt(s.prior_pii[0], "guard values")) is not None:
            s.prior_pii = json.loads(plain)
    return s


def guard_unreadable(session: AnalysisSession) -> bool:
    """A thread whose saved PII guard values this server can't read (`_decrypt`)."""
    return len(session.prior_pii) == 1 and session.prior_pii[0].startswith(_ENC_PREFIX)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _naive_now() -> datetime:
    """For the zone-less timestamp columns of analysis_sessions: UTC written as is. An aware value
    would be converted to the database server's time zone and then read back as UTC."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _utc(dt: datetime) -> datetime:
    """Older columns are stored without a zone (they hold UTC): say so, or a browser reads them
    as local time and puts a thread in the wrong date group."""
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


TITLE_MAX = 120
_QUESTION_IN_TITLE = 60


def make_title(dataset_name: str | None, question: str | None) -> str:
    """A thread's title, by code (no LLM call): dataset name + the first question."""
    q = " ".join((question or "").split())
    if len(q) > _QUESTION_IN_TITLE:
        q = q[:_QUESTION_IN_TITLE - 1].rstrip() + "…"
    name = dataset_name or "Analysis"
    return f"{name} · {q}" if q else name


def conn_key(cfg: ConnectorConfig) -> str:
    """Which live source this is: type + connection + table/sheet/url. Keyed with ENCRYPTION_KEY,
    because the connection string is a secret; two databases with a same-named table differ."""
    from api.config import settings
    where = [cfg.type.value, cfg.connection_string, cfg.table_name, cfg.spreadsheet_id,
             cfg.sheet_name, cfg.url]
    return hmac.new(settings.encryption_key.encode(), "|".join(str(w or "") for w in where).encode(),
                    hashlib.sha256).hexdigest()[:32]


def _restore_file(path: str | None, write_file: Callable[[], str]) -> None:
    """The same bytes uploaded again after the file was lost (a moved uploads volume): put them
    back where the version and its threads expect them, or nothing on it could ever run again."""
    if not path or Path(path).is_file():
        return
    new = Path(write_file())
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    os.replace(new, path)


def _same_columns(a: list[str], b: list[str]) -> bool:
    return sorted(c.strip().lower() for c in a) == sorted(c.strip().lower() for c in b)


def _dedup_scope(live: "list[Dataset]", dataset_id: str | None) -> "list[Dataset] | None":
    """The datasets an upload's bytes dedup into, THE rule for both stores: an explicit dataset
    ("Upload new version") only itself, and never an import's or a live source's (5.8c red-team
    3); else each of the user's live uploads. None: `dataset_id` isn't one of this user's
    uploads."""
    if dataset_id is None:
        return [d for d in live if d.kind == "upload"]
    return next(([d] for d in live if d.id == dataset_id and d.kind == "upload"), None)


def _hit(live: "list[Dataset]", dataset_id: str | None,
         content_hash: str) -> "tuple[Dataset, DatasetVersion] | None":
    """The version already holding these bytes in the upload's scope; None if they are new there."""
    return next(((d, v) for d in _dedup_scope(live, dataset_id) or [] for v in d.versions
                 if v.content_hash == content_hash), None)


async def _existing(live: "list[Dataset]", dataset_id: str | None, content_hash: str,
                    write_file: Callable[[], str]) -> "tuple[Dataset, DatasetVersion, str] | None":
    """_hit, its file restored if it was lost (under the upload lock: register_upload)."""
    if (hit := _hit(live, dataset_id, content_hash)) is None:
        return None
    await asyncio.to_thread(_restore_file, hit[1].file_path, write_file)
    return *hit, "existing"


def _existing_unlocked(live: "list[Dataset]", dataset_id: str | None, content_hash: str,
                       reader_version: int) -> "tuple[Dataset, DatasetVersion, str] | None":
    """existing_upload's answer, outside the lock: a hit whose file is still there and that the
    current reader read (1b-3d-3: an older reader's bytes are read again, then restamped by
    register_upload). Never a restore here: a delete racing it would have its file written back
    with no dataset left (1b-1 review); a lost file is restored by register_upload, under the
    lock, after the read."""
    hit = _hit(live, dataset_id, content_hash)
    return (*hit, "existing") if hit and hit[1].reader_version == reader_version \
        and hit[1].file_path and Path(hit[1].file_path).is_file() else None


def _restamp(v: "DatasetVersion", reader_version: int, columns: list[str],
             rows: int | None) -> bool:
    """A version's bytes read again by this reader: its stamp and what the reader read, set in
    place (one version per bytes: the unique hash). True when it changed (Postgres writes it)."""
    if v.reader_version == reader_version:
        return False
    v.reader_version, v.columns, v.rows = reader_version, list(columns), rows
    return True


def _delete_upload(path: str | None, user_id: str) -> None:
    """Remove an upload file, only if it is inside this user's upload folder."""
    from connectors.csv_connector import check_upload_owner
    if not path:
        return
    if reason := check_upload_owner(path, user_id):   # kept, said (review 1b-3d-2: no trace)
        logging.getLogger(__name__).warning("upload not deleted: %s", reason)
        return
    Path(path).unlink(missing_ok=True)


@dataclass
class DatasetVersion:
    id: str
    dataset_id: str
    version: int
    content_hash: str
    file_path: str | None
    rows: int | None
    columns: list[str]
    created_at: datetime
    # the reader that read these bytes (csv_connector.READER_VERSION); None: before 1b-3d-3
    reader_version: int | None

    def public(self) -> dict:
        return {"id": self.id, "version": self.version, "content_hash": self.content_hash,
                "rows": self.rows, "columns": self.columns,
                "created_at": _utc(self.created_at).isoformat()}


@dataclass
class Dataset:
    id: str
    user_id: str
    name: str
    kind: str                                  # "upload" | "live"
    created_at: datetime
    versions: list[DatasetVersion] = field(default_factory=list)   # oldest first
    config: ConnectorConfig | None = None      # live sources only, secrets decrypted

    @property
    def latest(self) -> DatasetVersion | None:
        return self.versions[-1] if self.versions else None

    def public(self, analyses: int = 0) -> dict:
        return {"id": self.id, "name": self.name, "kind": self.kind,
                "created_at": _utc(self.created_at).isoformat(), "analyses": analyses,
                "latest": self.latest.public() if self.latest else None,
                "versions": [v.public() for v in self.versions],
                "source": self.config.type.value if self.config else "csv"}


# ── SaaS imports (5.8c, ADR-0010 amendment) ────────────────────────────────────────────────────
# When a refresh may start: the one rule, read by both stores (Postgres under the row's lock).
REFRESH_DEADLINE_S = 15 * 60     # a refresh past it is a failure, never a partial copy
_REFRESH_MARGIN_S = 2 * 60       # past deadline + margin a "refreshing" row was interrupted
REFRESH_GAP_S = 30 * 60          # after a good refresh (Stripe's read allowance, research §2)
REFRESH_ATTEMPTS_PER_HOUR = 3    # failed ones too: each can cost ~1,000 reads


@dataclass
class ImportRecord:
    """A user's link to one vendor account (GLOSSARY: Import). `secrets` decrypted; never in
    `public()`. `status`: per table {as_of, rows, cut_from, unchanged, error: {code, what}}."""
    id: str
    user_id: str
    vendor: str
    account: str
    test_mode: bool
    secrets: dict
    tables: dict                     # table name → its dataset id
    window_from: str | None          # ISO date: "the last 12 months" from it, or everything
    state: str                       # idle | refreshing | failed
    owner: str | None                # the refresh holding the row (a token)
    started_at: datetime | None
    last_success_at: datetime | None
    attempts: int
    attempts_since: datetime | None
    status: dict
    progress: dict | None
    created_at: datetime

    def interrupted(self, now: datetime) -> bool:
        """A refresh that should have ended long ago: its process died (a restart, a kill)."""
        return self.state == "refreshing" and (
            self.started_at is None
            or now - _utc(self.started_at) > timedelta(seconds=REFRESH_DEADLINE_S
                                                         + _REFRESH_MARGIN_S))

    def public(self, now: datetime) -> dict:
        state = "failed" if self.interrupted(now) else self.state
        iso = lambda d: _utc(d).isoformat() if d else None   # noqa: E731
        return {"id": self.id, "vendor": self.vendor, "account": self.account,
                "test_mode": self.test_mode, "tables": self.tables, "window_from": self.window_from,
                "state": state, "interrupted": self.interrupted(now),
                "started_at": iso(self.started_at), "last_success_at": iso(self.last_success_at),
                "status": self.status, "progress": self.progress if state == "refreshing" else None,
                "created_at": iso(self.created_at)}


def claim_verdict(rec: ImportRecord, now: datetime) -> str:
    """'claimed', or why a refresh can't start now: 'running', 'too_soon', 'too_many'."""
    if rec.state == "refreshing" and not rec.interrupted(now):
        return "running"
    if rec.last_success_at and now - _utc(rec.last_success_at) < timedelta(seconds=REFRESH_GAP_S):
        return "too_soon"
    recent = rec.attempts_since and now - _utc(rec.attempts_since) < timedelta(hours=1)
    if recent and rec.attempts >= REFRESH_ATTEMPTS_PER_HOUR:
        return "too_many"
    return "claimed"


def _claimed(rec: ImportRecord, token: str, now: datetime) -> dict:
    """The fields a claim sets (both stores)."""
    recent = rec.attempts_since and now - _utc(rec.attempts_since) < timedelta(hours=1)
    return {"state": "refreshing", "owner": token, "started_at": now, "progress": None,
            "attempts": rec.attempts + 1 if recent else 1,
            "attempts_since": rec.attempts_since if recent else now}


def _interrupted_end(tables, status: dict, started_at: datetime | None, now: datetime) -> dict:
    """The fields that end a refresh its process died in (both stores, at the API's start): failed,
    its holder gone, and each table it hadn't finished (no `as_of` or `failed_at` since its start)
    said interrupted, its last good copy kept: what a graceful shutdown's `fail()` writes
    (connectors/imports.py; that module imports this one, so the error is written out here).
    `status`: the stored one, never a record's presented copy (`_key_said`). The hour's tries are
    kept: they brake a refresh that kills the API each time it runs."""
    since = _utc(started_at) if started_at else None

    def done(s: dict) -> bool:
        """Finished since the start; a stamp that can't be read (malformed, naive) isn't: the table
        is said interrupted and the other rows still end (one transaction: a raise rolls back all)."""
        try:
            return since is not None and any(
                s.get(k) and datetime.fromisoformat(s[k]) >= since for k in ("as_of", "failed_at"))
        except (TypeError, ValueError):
            return False
    out = dict(status) if isinstance(status, dict) else {}
    for t in tables:
        s = out.get(t) if isinstance(out.get(t), dict) else {}
        if not done(s):
            out[t] = {**{k: v for k, v in s.items() if k != "filed"},
                      "error": {"code": "interrupted", "what": ""}, "failed_at": now.isoformat()}
    return {"state": "failed", "owner": None, "progress": None, "status": out}


_KEY_FAILURES = {"bad_key", "permission", "protected_data", "key_unreadable"}   # a new key mends


def _rekeyed(rec: ImportRecord, secrets: dict) -> dict:
    """The fields a new key resets (both stores; audit 1): the running refresh loses the row
    (it held the old key), the old key's failures and its hourly tries go with it. The same key
    saved again resets no tries, nor a working key swapped for another: only a key that mends a
    key's failure does (security review: else the hour's limit is a key swap away)."""
    mends = secrets != rec.secrets and any(
        (s.get("error") or {}).get("code") in _KEY_FAILURES for s in rec.status.values())
    status = {t: {**s, "error": None} if mends and (s.get("error") or {}).get("code")
              in _KEY_FAILURES else s for t, s in rec.status.items()}
    failed = any(s.get("error") for s in status.values())
    # the row never stays "refreshing" once its refresh has lost it (owner cleared)
    fields = {"owner": None, "progress": None, "status": status,
              "state": "failed" if failed else "idle"}
    return {**fields, "attempts": 0, "attempts_since": None} if mends else fields


def _enc_secrets(secrets: dict) -> str:
    return _ENC_PREFIX + _fernet().encrypt(json.dumps(secrets).encode()).decode()


def _dec_secrets(stored: str) -> dict:
    """An import's key, or {} when this server can't read it (`_decrypt`): the key is never used,
    the record stays listed, said and removable (6b L1: one such record 500'd every import route
    of its user)."""
    plain = _decrypt(stored, "import key")
    return json.loads(plain) if plain is not None else {}


def _key_said(rec: ImportRecord) -> ImportRecord:
    """A record whose key can't be read says so on every table (`key_unreadable`, a key failure
    a new key mends); never refreshed with no key (connectors.imports.refresh)."""
    if rec.secrets:
        return rec
    rec.status = {t: {**rec.status.get(t, {}), "error": {"code": "key_unreadable"}}
                  for t in rec.tables}
    return rec


def _latest_is(versions: list[DatasetVersion], content_hash: str) -> bool:
    """An import's "nothing new": equal to the latest version only (red-team 3: a window
    switched back matched an older version and the latest stayed the stale one)."""
    return bool(versions) and versions[-1].content_hash.split("-")[0] == content_hash


def _unchanged(versions: list[DatasetVersion], content_hash: str, reader_version: int) -> bool:
    """import_unchanged's rule, both stores: the latest's bytes, read by the current reader."""
    return _latest_is(versions, content_hash) and versions[-1].reader_version == reader_version


def _version_hash(versions: list[DatasetVersion], content_hash: str) -> str:
    """The hash a new import version is stored under: its own, or, when an older version has
    the same bytes (unique per dataset), the hash with its version number after it.
    ponytail: the stored hash then isn't the bytes' alone; `_latest_is` reads past the suffix."""
    taken = {v.content_hash for v in versions}
    return content_hash if content_hash not in taken else \
        f"{content_hash}-{_next_version(versions)}"


def _next_version(versions: list[DatasetVersion]) -> int:
    """After the highest, never the count: a version split off leaves a gap (code review 2)."""
    return max((v.version for v in versions), default=0) + 1


def _own_upload(data: str) -> tuple[str, str] | None:
    """A pre-5.6b thread's own upload (no dataset): (path, user). A dataset's files are the
    dataset's, deleted with it, never with a thread."""
    s = AnalysisSession.model_validate_json(data)
    cfg = s.connector_config
    if s.dataset_id is None and cfg is not None and cfg.type.value == "csv" and cfg.file_path:
        return cfg.file_path, s.user_id
    return None


class DatasetGone(Exception):
    """The thread's dataset (or version) was deleted, or the version moved, meanwhile."""


class DatasetConflict(Exception):
    """The version already has analyses (it can no longer be split off)."""


class Base(DeclarativeBase):
    pass


class SessionRecord(Base):
    __tablename__ = "analysis_sessions"

    session_id = Column(String, primary_key=True)
    user_id = Column(String, nullable=False, index=True)
    data = Column(Text, nullable=False)          # full AnalysisSession as JSON
    dataset_name = Column(String, nullable=True)
    file_hash = Column(String, nullable=True, index=True)
    status = Column(String, nullable=False, default="in_progress")
    created_at = Column(DateTime, default=_naive_now)
    updated_at = Column(DateTime, default=_naive_now, onupdate=_naive_now)
    # Phase 5.6b: the workspace sidebar reads only these columns, never `data`.
    dataset_id = Column(String, nullable=True, index=True)
    dataset_version_id = Column(String, nullable=True)
    title = Column(String, nullable=True)
    questions = Column(Text, nullable=False, default="")
    pinned = Column(Boolean, nullable=False, default=False)
    archived = Column(Boolean, nullable=False, default=False)
    deleted_at = Column(DateTime(timezone=True), nullable=True)   # tombstone only


class DashboardChart(Base):
    __tablename__ = "dashboard_charts"

    id = Column(String, primary_key=True)
    user_id = Column(String, nullable=False, index=True)
    session_id = Column(String, nullable=False)
    chart_data = Column(Text, nullable=False)    # ChartConfig as JSON
    pinned_at = Column(DateTime, default=lambda: _naive_now())


class DatasetRow(Base):
    __tablename__ = "datasets"

    id = Column(String, primary_key=True)
    user_id = Column(String, nullable=False, index=True)
    name = Column(String, nullable=False)
    kind = Column(String, nullable=False)                 # upload | live
    conn_key = Column(String, nullable=True, index=True)  # live sources: conn_key(cfg)
    config = Column(Text, nullable=True)                  # live: ConnectorConfig, secrets encrypted
    created_at = Column(DateTime(timezone=True), nullable=False)
    deleted_at = Column(DateTime(timezone=True), nullable=True)


class DatasetVersionRow(Base):
    __tablename__ = "dataset_versions"
    __table_args__ = (UniqueConstraint("dataset_id", "content_hash"),
                      UniqueConstraint("dataset_id", "version"))

    id = Column(String, primary_key=True)
    dataset_id = Column(String, nullable=False, index=True)
    user_id = Column(String, nullable=False, index=True)
    version = Column(Integer, nullable=False)
    content_hash = Column(String, nullable=False, index=True)
    file_path = Column(String, nullable=True)
    rows = Column(Integer, nullable=True)
    columns = Column(Text, nullable=False)                # JSON list of column names
    created_at = Column(DateTime(timezone=True), nullable=False)
    reader_version = Column(Integer, nullable=True)       # NULL: read before 1b-3d-3, stale


class ImportRow(Base):
    __tablename__ = "imports"

    id = Column(String, primary_key=True)
    user_id = Column(String, nullable=False, index=True)
    vendor = Column(String, nullable=False)
    account = Column(String, nullable=False)
    test_mode = Column(Boolean, nullable=False)
    secrets = Column(Text, nullable=False)               # Fernet: the key, never plain at rest
    tables = Column(Text, nullable=False)                # JSON {table: dataset id}
    window_from = Column(String, nullable=True)
    state = Column(String, nullable=False)
    owner = Column(String, nullable=True)
    started_at = Column(DateTime(timezone=True), nullable=True)
    last_success_at = Column(DateTime(timezone=True), nullable=True)
    attempts = Column(Integer, nullable=False, default=0)
    attempts_since = Column(DateTime(timezone=True), nullable=True)
    status = Column(Text, nullable=False)                # JSON, per table
    progress = Column(Text, nullable=True)               # JSON
    created_at = Column(DateTime(timezone=True), nullable=False)
    deleted_at = Column(DateTime(timezone=True), nullable=True)


def _import(r: ImportRow) -> ImportRecord:
    return _key_said(ImportRecord(
        id=r.id, user_id=r.user_id, vendor=r.vendor, account=r.account, test_mode=r.test_mode,
        secrets=_dec_secrets(r.secrets), tables=json.loads(r.tables), window_from=r.window_from,
        state=r.state, owner=r.owner, started_at=r.started_at, last_success_at=r.last_success_at,
        attempts=r.attempts, attempts_since=r.attempts_since, status=json.loads(r.status),
        progress=json.loads(r.progress) if r.progress else None, created_at=r.created_at))


def _summary(sid: str, m: dict) -> SessionSummary:
    return SessionSummary(
        session_id=sid, title=m.get("title"), dataset_id=m.get("dataset_id"),
        dataset_name=m.get("dataset_name"), questions=m.get("questions") or "",
        pinned=bool(m.get("pinned")), archived=bool(m.get("archived")), status=m["status"],
        created_at=_utc(m["created_at"]), updated_at=_utc(m["updated_at"]))


def _session_meta(session: AnalysisSession) -> dict:
    """The columns a save copies from the session itself."""
    return {"dataset_name": session.dataset_name, "file_hash": session.file_hash,
            "status": session.status, "dataset_id": session.dataset_id,
            "dataset_version_id": session.dataset_version_id}


class InMemorySessionStore:
    """Fallback store for local dev when PostgreSQL is unavailable."""

    def __init__(self) -> None:
        # session_id -> {"data": json_str, "meta": {user_id, title, questions, pinned, archived,
        #                deleted_at, created_at, updated_at, + _session_meta}}
        self._sessions: dict[str, dict] = {}
        self._charts: dict[str, dict] = {}
        self._datasets: dict[str, dict] = {}   # id -> {user_id, name, kind, conn_key, config,
                                               #        created_at, deleted_at}
        self._versions: dict[str, DatasetVersion] = {}
        self._upload_lock = asyncio.Lock()
        self._imports: dict[str, dict] = {}    # id -> {rec: ImportRecord (no secrets),
                                               #        secrets: encrypted, deleted_at}

    async def init(self) -> None:
        pass

    def _live(self, session_id: str) -> dict | None:
        e = self._sessions.get(session_id)
        return e if e and e["meta"]["deleted_at"] is None else None

    # ── Threads ────────────────────────────────────────────────────────────────

    async def create(self, session: AnalysisSession, title: str | None = None) -> None:
        if session.session_id in self._sessions:
            raise ValueError(f"session {session.session_id} exists")
        did, vid = session.dataset_id, session.dataset_version_id
        if did and (did not in self._datasets or self._datasets[did]["deleted_at"] is not None
                    or vid and (vid not in self._versions
                                or self._versions[vid].dataset_id != did)):
            raise DatasetGone(did)
        now = _now()
        self._sessions[session.session_id] = {"data": session.model_dump_json(), "meta": {
            "user_id": session.user_id, "title": title, "questions": "", "pinned": False,
            "archived": False, "deleted_at": None, "created_at": now, "updated_at": now,
            **_session_meta(session)}}

    async def save(self, session: AnalysisSession) -> bool:
        entry = self._live(session.session_id)
        if entry is None:   # deleted (or never created): a late write must not bring it back
            return False
        entry["data"] = session.model_dump_json()
        entry["meta"].update(_session_meta(session), updated_at=_now())
        return True

    async def note_question(self, session_id: str, question: str) -> None:
        """A new question: searchable, and it brings an archived thread back."""
        if entry := self._live(session_id):
            m = entry["meta"]
            m["questions"] = f"{m['questions']}\n{question}".strip()
            m["archived"], m["updated_at"] = False, _now()

    async def load(self, session_id: str) -> AnalysisSession | None:
        entry = self._live(session_id)
        return AnalysisSession.model_validate_json(entry["data"]) if entry else None

    async def get_summary(self, session_id: str, user_id: str) -> SessionSummary | None:
        entry = self._live(session_id)
        if not entry or entry["meta"]["user_id"] != user_id:
            return None
        return _summary(session_id, entry["meta"])

    async def list_sessions(self, user_id: str, limit: int = 500,
                            dataset_id: str | None = None) -> list[SessionSummary]:
        items = [(sid, e["meta"]) for sid, e in self._sessions.items()
                 if e["meta"]["user_id"] == user_id and e["meta"]["deleted_at"] is None
                 and (dataset_id is None or e["meta"]["dataset_id"] == dataset_id)]
        items.sort(key=lambda kv: kv[1]["updated_at"], reverse=True)
        return [_summary(sid, m) for sid, m in items[:limit]]

    async def update_thread(self, session_id: str, user_id: str, **fields) -> bool:
        entry = self._live(session_id)
        if not entry or entry["meta"]["user_id"] != user_id:
            return False
        entry["meta"].update(fields)
        return True

    async def tombstone(self, session_id: str, user_id: str) -> bool:
        entry = self._live(session_id)
        if not entry or entry["meta"]["user_id"] != user_id:
            return False
        entry["meta"]["deleted_at"] = _now()
        return True

    async def tombstoned(self) -> list[tuple[str, str, datetime]]:
        return [(sid, e["meta"]["user_id"], e["meta"]["deleted_at"])
                for sid, e in self._sessions.items() if e["meta"]["deleted_at"] is not None]

    async def idle_threads(self, before: datetime) -> list[tuple[str, str]]:
        return [(sid, e["meta"]["user_id"]) for sid, e in self._sessions.items()
                if e["meta"]["deleted_at"] is None and _utc(e["meta"]["updated_at"]) < before]

    async def session_ids(self) -> set[str]:
        """Every thread that still has a row, deleted or not (the orphan sweep keeps these)."""
        return set(self._sessions)

    async def purge_session(self, session_id: str) -> None:
        """The last purge step: pinned charts, cached files, then the row (the tombstone)."""
        for cid in [c for c, v in self._charts.items() if v["session_id"] == session_id]:
            self._charts.pop(cid)
        delete_session_files(session_id)
        entry = self._sessions.get(session_id)
        if entry and (own := _own_upload(entry["data"])) and not any(
                v.file_path == own[0] for v in self._versions.values()) and not any(
                _own_upload(e["data"]) == own for sid, e in self._sessions.items()
                if sid != session_id):   # another thread (pre-5.6b) still reads that file
            _delete_upload(*own)
        self._sessions.pop(session_id, None)

    async def count_rows(self, *, session_id: str | None = None,
                         dataset_id: str | None = None) -> dict[str, int]:
        """Rows left per table for a thread or dataset (the deletion test)."""
        return {
            "analysis_sessions": sum(1 for sid, e in self._sessions.items()
                                     if sid == session_id
                                     or dataset_id and e["meta"]["dataset_id"] == dataset_id),
            "dashboard_charts": sum(1 for v in self._charts.values()
                                    if v["session_id"] == session_id),
            "datasets": int(dataset_id in self._datasets),
            "dataset_versions": sum(1 for v in self._versions.values()
                                    if v.dataset_id == dataset_id),
        }

    # ── Dashboard chart pinning ────────────────────────────────────────────────

    async def pin_chart(self, user_id: str, session_id: str, chart_data: dict) -> bool:
        """False (nothing changed) if the chart id is another user's pin."""
        from orchestrator.state import ChartConfig
        chart = ChartConfig.model_validate(chart_data)
        if self._charts.get(chart.id, {}).get("user_id", user_id) != user_id:
            return False
        self._charts[chart.id] = {
            "user_id": user_id,
            "session_id": session_id,
            "chart": chart.model_dump(),
        }
        return True

    async def get_dashboard(self, user_id: str,
                            session_ids: set[str] | None = None) -> list[dict]:
        return [v["chart"] for v in self._charts.values() if v["user_id"] == user_id
                and self._live(v["session_id"])
                and (session_ids is None or v["session_id"] in session_ids)]

    async def unpin_chart(self, chart_id: str, user_id: str) -> None:
        # Mirror PG store: only the owner may unpin. A bare pop() would let
        # any caller delete any user's chart by id.
        existing = self._charts.get(chart_id)
        if existing and existing["user_id"] == user_id:
            self._charts.pop(chart_id, None)

    async def get_latest_analysis(self, user_id: str) -> AnalysisSession | None:
        candidates: list[AnalysisSession] = []
        for entry in self._sessions.values():
            if entry["meta"]["user_id"] != user_id or entry["meta"]["deleted_at"] is not None:
                continue
            s = AnalysisSession.model_validate_json(entry["data"])
            if s.insight_report is not None:
                candidates.append(s)
        if not candidates:
            return None
        return max(candidates, key=lambda s: s.updated_at)

    # ── Datasets ───────────────────────────────────────────────────────────────

    def _dataset(self, did: str) -> Dataset:
        d = self._datasets[did]
        cfg = ConnectorConfig.model_validate_json(d["config"]) if d["config"] else None
        return Dataset(id=did, user_id=d["user_id"], name=d["name"], kind=d["kind"],
                       created_at=d["created_at"], config=_dec_config(cfg) if cfg else None,
                       versions=sorted((v for v in self._versions.values()
                                        if v.dataset_id == did), key=lambda v: v.version))

    def _live_datasets(self, user_id: str) -> list[str]:
        return [did for did, d in self._datasets.items()
                if d["user_id"] == user_id and d["deleted_at"] is None]

    def _new_dataset(self, user_id: str, name: str, kind: str, key: str | None = None,
                     config: ConnectorConfig | None = None) -> str:
        did = str(uuid.uuid4())
        self._datasets[did] = {"user_id": user_id, "name": name, "kind": kind, "conn_key": key,
                               "config": _enc_config(config).model_dump_json() if config else None,
                               "created_at": _now(), "deleted_at": None}
        return did

    def _add_version(self, did: str, content_hash: str, file_path: str | None, rows, columns,
                     user_id: str, reader_version: int) -> DatasetVersion:
        n = max((v.version for v in self._versions.values() if v.dataset_id == did), default=0)
        v = DatasetVersion(id=str(uuid.uuid4()), dataset_id=did, version=n + 1,
                           content_hash=content_hash, file_path=file_path, rows=rows,
                           columns=list(columns), created_at=_now(),
                           reader_version=reader_version)
        self._versions[v.id] = v
        return v

    async def register_upload(self, user_id: str, *, name: str, content_hash: str,
                              columns: list[str], rows: int | None,
                              write_file: Callable[[], str], reader_version: int,
                              dataset_id: str | None = None,
                              ) -> tuple[Dataset, DatasetVersion, str] | None:
        """Place an upload: (dataset, version, "existing" | "new_version" | "new_dataset").
        `write_file` is called only when the bytes are new; bytes already stored are restamped
        as `reader_version` read them. None: `dataset_id` isn't the user's."""
        async with self._upload_lock:
            live = [self._dataset(did) for did in self._live_datasets(user_id)]
            if _dedup_scope(live, dataset_id) is None:
                return None
            if placed := await _existing(live, dataset_id, content_hash, write_file):
                _restamp(placed[1], reader_version, columns, rows)   # the stored object itself
                return placed
            target = dataset_id or next(
                (d.id for d in sorted(live, key=lambda d: d.created_at, reverse=True)
                 if d.kind == "upload" and d.name.lower() == name.lower()
                 and d.latest and _same_columns(d.latest.columns, columns)), None)
            path = await asyncio.to_thread(write_file)   # up to 50 MB: off the event loop
            status = "new_version" if target else "new_dataset"
            did = target or self._new_dataset(user_id, name, "upload")
            v = self._add_version(did, content_hash, path, rows, columns, user_id,
                                  reader_version)
            return self._dataset(did), v, status

    async def existing_upload(self, user_id: str, *, content_hash: str, reader_version: int,
                              dataset_id: str | None = None,
                              ) -> tuple[Dataset, DatasetVersion, str] | None:
        """register_upload's "existing", asked by hash before the file is read (U21); None when
        the bytes are new to that scope, an older reader read them (1b-3d-3), or the dataset
        isn't the user's (register_upload says which, after the read)."""
        live = [self._dataset(did) for did in self._live_datasets(user_id)]
        return _existing_unlocked(live, dataset_id, content_hash, reader_version)

    async def ensure_live_dataset(self, user_id: str, name: str,
                                  config: ConnectorConfig) -> Dataset:
        key = conn_key(config)
        for did in self._live_datasets(user_id):
            if self._datasets[did]["conn_key"] == key:
                self._datasets[did]["config"] = _enc_config(config).model_dump_json()
                return self._dataset(did)
        return self._dataset(self._new_dataset(user_id, name, "live", key, config))

    async def get_dataset(self, dataset_id: str, user_id: str) -> Dataset | None:
        return self._dataset(dataset_id) if dataset_id in self._live_datasets(user_id) else None

    async def get_version(self, version_id: str,
                          user_id: str) -> tuple[Dataset, DatasetVersion] | None:
        v = self._versions.get(version_id)
        if v is None or v.dataset_id not in self._live_datasets(user_id):
            return None
        return self._dataset(v.dataset_id), v

    async def version_by_path(self, file_path: str,
                              user_id: str) -> tuple[Dataset | None, DatasetVersion] | None:
        """The version stored at this upload path: (its dataset, or None if that dataset was
        deleted, version). None: the path is no dataset's (a pre-5.6b upload)."""
        v = next((v for v in self._versions.values() if v.file_path == file_path
                  and self._datasets[v.dataset_id]["user_id"] == user_id), None)
        if v is None:
            return None
        return (self._dataset(v.dataset_id) if v.dataset_id in self._live_datasets(user_id)
                else None), v

    async def list_datasets(self, user_id: str) -> list[tuple[Dataset, int]]:
        """(dataset, live threads using it), newest first."""
        out = [(self._dataset(did), sum(1 for e in self._sessions.values()
                                        if e["meta"]["dataset_id"] == did
                                        and e["meta"]["deleted_at"] is None))
               for did in self._live_datasets(user_id)]
        return sorted(out, key=lambda x: x[0].created_at, reverse=True)

    async def rename_dataset(self, dataset_id: str, user_id: str, name: str) -> bool:
        if dataset_id not in self._live_datasets(user_id):
            return False
        self._datasets[dataset_id]["name"] = name
        return True

    async def split_version(self, version_id: str, user_id: str) -> Dataset | None:
        """D2 undo: move a version into a dataset of its own. DatasetConflict once it has
        analyses (their reports cite it as a version of its dataset) or if it is version 1."""
        got = await self.get_version(version_id, user_id)
        if got is None:
            return None
        ds, v = got
        if v.version == 1 or any(e["meta"]["dataset_version_id"] == version_id
                                 for e in self._sessions.values()):
            raise DatasetConflict(version_id)
        did = self._new_dataset(user_id, ds.name, "upload")
        v.dataset_id, v.version = did, 1
        return self._dataset(did)

    async def tombstone_dataset(self, dataset_id: str, user_id: str) -> list[str] | None:
        """Hide a dataset and every thread on it; returns those threads (None: not yours)."""
        # not while an upload is being placed (it may be placing it here), as Postgres's.
        # ponytail: one lock for all users of the dev store; per user (as Postgres) if it ever serves many
        async with self._upload_lock:
            if dataset_id not in self._live_datasets(user_id):
                return None
            now = _now()
            self._datasets[dataset_id]["deleted_at"] = now
            sids = [sid for sid, e in self._sessions.items()
                    if e["meta"]["dataset_id"] == dataset_id and e["meta"]["deleted_at"] is None]
            for sid in sids:
                self._sessions[sid]["meta"]["deleted_at"] = now
            return sids

    async def tombstoned_datasets(self) -> list[tuple[str, str]]:
        return [(did, d["user_id"]) for did, d in self._datasets.items()
                if d["deleted_at"] is not None]

    async def idle_datasets(self, before: datetime) -> list[tuple[str, str]]:
        """Datasets no thread uses whose newest upload is older than `before`."""
        used = {e["meta"]["dataset_id"] for e in self._sessions.values()}
        last = {}
        for v in self._versions.values():
            last[v.dataset_id] = max(last.get(v.dataset_id, v.created_at), v.created_at)
        return [(did, d["user_id"]) for did, d in self._datasets.items()
                if d["deleted_at"] is None and did not in used and d["kind"] != "import"
                and last.get(did, d["created_at"]) < before]

    async def tombstone_threads_of(self, dataset_id: str) -> list[str]:
        """A deleted dataset's threads that are still live (none, unless a write raced the
        delete): tombstoned, so the dataset's purge isn't blocked forever."""
        sids = [sid for sid, e in self._sessions.items() if e["meta"]["dataset_id"] == dataset_id
                and e["meta"]["deleted_at"] is None]
        for sid in sids:
            self._sessions[sid]["meta"]["deleted_at"] = _now()
        return sids

    async def upload_paths(self) -> set[str]:
        """Every upload file something still points at: dataset versions and pre-5.6b threads."""
        return {v.file_path for v in self._versions.values() if v.file_path} | {
            own[0] for e in self._sessions.values() if (own := _own_upload(e["data"]))}

    async def purge_dataset(self, dataset_id: str) -> bool:
        """Files, versions, then the dataset row. False while threads on it still exist."""
        if any(e["meta"]["dataset_id"] == dataset_id for e in self._sessions.values()):
            return False
        d = self._datasets.get(dataset_id)
        for vid in [vid for vid, v in self._versions.items() if v.dataset_id == dataset_id]:
            _delete_upload(self._versions[vid].file_path, d["user_id"] if d else "")
            self._versions.pop(vid)
        self._datasets.pop(dataset_id, None)
        return True

    # ── SaaS imports ─────────────────────────────────────────────────────────────

    def _import_rec(self, import_id: str, user_id: str | None = None) -> ImportRecord | None:
        stored = self._imports.get(import_id)
        if stored is None or stored["deleted_at"] or (user_id and stored["rec"].user_id != user_id):
            return None
        rec = stored["rec"]   # a copy out: a caller's changes never reach the store
        return _key_said(ImportRecord(**{**rec.__dict__, "secrets": _dec_secrets(stored["secrets"]),
                                         "tables": dict(rec.tables),
                                         "status": json.loads(json.dumps(rec.status))}))

    def _import_set(self, import_id: str, **fields) -> None:
        stored = self._imports[import_id]
        if "secrets" in fields:   # encrypted at rest, as on Postgres
            stored["secrets"] = _enc_secrets(fields.pop("secrets"))
        for k, v in fields.items():
            setattr(stored["rec"], k, v)

    async def create_import(self, user_id: str, *, vendor: str, account: str, test_mode: bool,
                            secrets: dict, tables: dict[str, str],
                            window_from: str | None = None) -> ImportRecord:
        """An import and one dataset per table (`tables`: name → the dataset's name)."""
        ids = {t: self._new_dataset(user_id, label, "import") for t, label in tables.items()}
        rec = ImportRecord(id=str(uuid.uuid4()), user_id=user_id, vendor=vendor, account=account,
                           test_mode=test_mode, secrets={}, tables=ids,
                           window_from=window_from, state="idle", owner=None, started_at=None,
                           last_success_at=None, attempts=0, attempts_since=None, status={},
                           progress=None, created_at=_now())
        self._imports[rec.id] = {"rec": rec, "secrets": _enc_secrets(secrets), "deleted_at": None}
        return ImportRecord(**{**rec.__dict__, "secrets": secrets, "tables": dict(ids)})

    async def get_import(self, import_id: str, user_id: str) -> ImportRecord | None:
        return self._import_rec(import_id, user_id)

    async def list_imports(self, user_id: str) -> list[ImportRecord]:
        return sorted((r for i in self._imports if (r := self._import_rec(i, user_id))),
                      key=lambda r: r.created_at, reverse=True)

    async def claim_refresh(self, import_id: str, user_id: str, token: str,
                            now: datetime) -> str | None:
        rec = self._import_rec(import_id, user_id)
        if rec is None:
            return None
        verdict = claim_verdict(rec, now)
        if verdict == "claimed":
            self._import_set(import_id, **_claimed(rec, token, now))
        return verdict

    async def save_refresh(self, import_id: str, token: str, *, status: dict | None = None,
                           progress: dict | None = None, state: str | None = None,
                           now: datetime | None = None,
                           started_at: datetime | None = None) -> bool:
        """The refresh holding `token` records its progress, a table's status, or its end
        (`state` idle: every table whole; failed: one wasn't). A write from a refresh that lost
        the row (taken over as interrupted) changes nothing. `started_at`: a refresh waiting for
        its turn re-stamps its claim (never read as interrupted while it waits), and stamps it
        once more at its turn (its deadline starts there: api/routes/imports.py)."""
        rec = self._import_rec(import_id)
        if rec is None or rec.owner != token:
            return False
        fields: dict = {} if started_at is None else {"started_at": started_at}
        if status is not None:
            fields["status"] = status
        if progress is not None:
            fields["progress"] = progress
        if state is not None:
            fields.update(state=state, owner=None, progress=None)
            if state == "idle":
                fields["last_success_at"] = now
        self._import_set(import_id, **fields)
        return True

    async def end_interrupted_refreshes(self, now: datetime) -> int:
        """At the API's start: every refresh still "refreshing" belonged to a process that died
        (one API process runs refreshes), so each ends as interrupted now (`_interrupted_end`).
        Here only for the stores' one contract: a memory store dies with its process."""
        ended = 0
        for i, stored in self._imports.items():
            rec = stored["rec"]
            if rec.state == "refreshing" and not stored["deleted_at"]:
                self._import_set(i, **_interrupted_end(rec.tables, json.loads(json.dumps(
                    rec.status)), rec.started_at, now))
                ended += 1
        return ended

    async def replace_import_key(self, import_id: str, user_id: str, *, secrets: dict,
                                 account: str, test_mode: bool) -> bool:
        rec = self._import_rec(import_id, user_id)
        if rec is None:
            return False
        self._import_set(import_id, secrets=secrets, account=account, test_mode=test_mode,
                         **_rekeyed(rec, secrets))
        return True

    async def set_import_window(self, import_id: str, user_id: str,
                                window_from: str | None) -> bool:
        if self._import_rec(import_id, user_id) is None:
            return False
        self._import_set(import_id, window_from=window_from)
        return True

    async def purge_imports(self, before: datetime) -> None:
        """The sweep: imports deleted before `before` leave no row (their tables went as asked)."""
        for i in [i for i, s in self._imports.items() if s["deleted_at"] and s["deleted_at"] < before]:
            del self._imports[i]

    async def delete_import(self, import_id: str, user_id: str, with_tables: bool) -> bool:
        """The import and its key go now; its tables too when asked (then as any dataset)."""
        rec = self._import_rec(import_id, user_id)
        if rec is None:
            return False
        self._imports[import_id]["deleted_at"] = _now()
        self._imports[import_id]["secrets"] = _enc_secrets({})   # the key goes now
        self._import_set(import_id, owner=None)   # a running refresh stops at its next write
        for did in rec.tables.values():
            if with_tables:
                await self.tombstone_dataset(did, user_id)
            else:   # kept: ordinary datasets from now on (no refresh files into them)
                self._datasets[did]["kind"] = "upload"
        return True

    async def add_import_version(self, user_id: str, dataset_id: str, *, content_hash: str,
                                 columns: list[str], rows: int | None,
                                 write_file: Callable[[], str], reader_version: int
                                 ) -> tuple[DatasetVersion, str] | None:
        """A refreshed table: ('unchanged' when equal to the latest version, restamped as
        `reader_version` read it, else a new one). None: not this user's import dataset."""
        async with self._upload_lock:   # a delete waits for the filing (Postgres: the row lock)
            if not self._import_dataset(user_id, dataset_id):
                return None
            versions = self._dataset(dataset_id).versions
            if _latest_is(versions, content_hash):
                _restamp(versions[-1], reader_version, columns, rows)
                return versions[-1], "unchanged"
            path = await asyncio.to_thread(write_file)
            stored = _version_hash(versions, content_hash)
            return (self._add_version(dataset_id, stored, path, rows, columns, user_id,
                                      reader_version), "new_version")

    def _import_dataset(self, user_id: str, dataset_id: str) -> bool:
        return dataset_id in self._live_datasets(user_id) \
            and self._datasets[dataset_id]["kind"] == "import"

    async def import_unchanged(self, user_id: str, dataset_id: str, *, content_hash: str,
                               reader_version: int) -> bool:
        """Hash-first refresh (1b-3d-3), asked before the reader runs: the latest version of
        this user's import dataset holds these bytes, read by `reader_version`. Outside the lock:
        only the refresh holding the import's row files into it."""
        return self._import_dataset(user_id, dataset_id) and _unchanged(
            self._dataset(dataset_id).versions, content_hash, reader_version)


class SessionStore:
    def __init__(self, database_url: str) -> None:
        # pool_pre_ping: a client that drops an SSE stream mid-query leaves a dead asyncpg
        # connection in the pool; without the ping the next request gets it and fails (5.5 live run).
        self._engine = create_async_engine(database_url, echo=False, pool_pre_ping=True)
        self._session_factory = async_sessionmaker(self._engine, expire_on_commit=False)

    async def init(self) -> None:
        async with self._engine.begin() as conn:
            await schema_lock(conn)
            await conn.run_sync(Base.metadata.create_all, tables=[
                SessionRecord.__table__, DashboardChart.__table__, DatasetRow.__table__,
                DatasetVersionRow.__table__, ImportRow.__table__])
            # Backfill columns on pre-existing PG tables. SQLite picks these up
            # at table-create time so we only run on the postgresql dialect.
            if self._engine.dialect.name == "postgresql":
                for ddl in (
                    "ADD COLUMN IF NOT EXISTS dataset_name VARCHAR",
                    "ADD COLUMN IF NOT EXISTS file_hash VARCHAR",
                    "ADD COLUMN IF NOT EXISTS status VARCHAR NOT NULL DEFAULT 'in_progress'",
                    "ADD COLUMN IF NOT EXISTS dataset_id VARCHAR",
                    "ADD COLUMN IF NOT EXISTS dataset_version_id VARCHAR",
                    "ADD COLUMN IF NOT EXISTS title VARCHAR",
                    "ADD COLUMN IF NOT EXISTS questions TEXT NOT NULL DEFAULT ''",
                    "ADD COLUMN IF NOT EXISTS pinned BOOLEAN NOT NULL DEFAULT false",
                    "ADD COLUMN IF NOT EXISTS archived BOOLEAN NOT NULL DEFAULT false",
                    "ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMP WITH TIME ZONE",
                ):
                    await conn.execute(text(f"ALTER TABLE analysis_sessions {ddl}"))
                # 1b-3d-3: the reader that read a version's bytes; NULL (every older row) is
                # stale, read again once (nullable, no default: no table rewrite)
                await conn.execute(text("ALTER TABLE dataset_versions "
                                        "ADD COLUMN IF NOT EXISTS reader_version INTEGER"))
                await conn.execute(text(
                    "CREATE INDEX IF NOT EXISTS ix_analysis_sessions_file_hash ON analysis_sessions(file_hash)"
                ))
                await conn.execute(text(
                    "CREATE INDEX IF NOT EXISTS ix_analysis_sessions_dataset_id "
                    "ON analysis_sessions(dataset_id)"))

    # ── Threads ────────────────────────────────────────────────────────────────

    _LIVE = SessionRecord.deleted_at.is_(None)
    _SUMMARY_COLS = (SessionRecord.session_id, SessionRecord.title, SessionRecord.dataset_id,
                     SessionRecord.dataset_name, SessionRecord.questions, SessionRecord.pinned,
                     SessionRecord.archived, SessionRecord.status, SessionRecord.created_at,
                     SessionRecord.updated_at)

    @staticmethod
    def _summary_row(row) -> SessionSummary:
        m = dict(row._mapping)
        return _summary(m.pop("session_id"), m)

    async def create(self, session: AnalysisSession, title: str | None = None) -> None:
        """Insert a thread. On a dataset, in one transaction with a share lock on the dataset and
        version rows: a dataset delete or a version split either sees this thread or makes this
        fail (DatasetGone), never a live thread on deleted data."""
        now = _naive_now()
        async with self._session_factory() as db:
            if did := session.dataset_id:
                live = (await db.execute(text(
                    "SELECT 1 FROM datasets WHERE id = :d AND deleted_at IS NULL FOR SHARE"),
                    {"d": did})).first()
                vid = session.dataset_version_id
                if not live or vid and not (await db.execute(text(
                        "SELECT 1 FROM dataset_versions WHERE id = :v AND dataset_id = :d "
                        "FOR SHARE"), {"v": vid, "d": did})).first():
                    raise DatasetGone(did)
            db.add(SessionRecord(session_id=session.session_id, user_id=session.user_id,
                                 data=_dump(session), title=title, questions="",
                                 pinned=False, archived=False, created_at=now, updated_at=now,
                                 **_session_meta(session)))
            await db.commit()

    async def save(self, session: AnalysisSession) -> bool:
        async with self._session_factory() as db:
            done = await db.execute(
                update(SessionRecord)
                .where(SessionRecord.session_id == session.session_id, self._LIVE)
                .values(data=_dump(session), updated_at=_naive_now(), **_session_meta(session)))
            await db.commit()
            return done.rowcount == 1

    async def note_question(self, session_id: str, question: str) -> None:
        async with self._session_factory() as db:
            await db.execute(text(
                "UPDATE analysis_sessions SET questions = trim(both E'\\n' from "
                "questions || E'\\n' || :q), archived = false, updated_at = :now "
                "WHERE session_id = :sid AND deleted_at IS NULL"),
                {"q": question, "sid": session_id, "now": _naive_now()})
            await db.commit()

    async def load(self, session_id: str) -> AnalysisSession | None:
        async with self._session_factory() as db:
            record = await db.get(SessionRecord, session_id)
            if not record or record.deleted_at is not None:
                return None
            return _load(record.data)

    async def get_summary(self, session_id: str, user_id: str) -> SessionSummary | None:
        async with self._session_factory() as db:
            row = (await db.execute(select(*self._SUMMARY_COLS).where(
                SessionRecord.session_id == session_id, SessionRecord.user_id == user_id,
                self._LIVE))).first()
            return self._summary_row(row) if row else None

    async def list_sessions(self, user_id: str, limit: int = 500,
                            dataset_id: str | None = None) -> list[SessionSummary]:
        q = select(*self._SUMMARY_COLS).where(SessionRecord.user_id == user_id, self._LIVE)
        if dataset_id is not None:
            q = q.where(SessionRecord.dataset_id == dataset_id)
        async with self._session_factory() as db:
            rows = (await db.execute(
                q.order_by(SessionRecord.updated_at.desc()).limit(limit))).all()
            return [self._summary_row(r) for r in rows]

    async def update_thread(self, session_id: str, user_id: str, **fields) -> bool:
        async with self._session_factory() as db:
            # A rename, pin or archive isn't activity: it keeps its place in the date groups and
            # its retention clock (the column's onupdate would move it to now).
            done = await db.execute(update(SessionRecord).where(
                SessionRecord.session_id == session_id, SessionRecord.user_id == user_id,
                self._LIVE).values(**fields, updated_at=SessionRecord.updated_at))
            await db.commit()
            return done.rowcount == 1

    async def tombstone(self, session_id: str, user_id: str) -> bool:
        return await self.update_thread(session_id, user_id, deleted_at=_now())

    async def tombstoned(self) -> list[tuple[str, str, datetime]]:
        async with self._session_factory() as db:
            rows = (await db.execute(select(
                SessionRecord.session_id, SessionRecord.user_id, SessionRecord.deleted_at)
                .where(SessionRecord.deleted_at.is_not(None)))).all()
            return [tuple(r) for r in rows]

    async def idle_threads(self, before: datetime) -> list[tuple[str, str]]:
        async with self._session_factory() as db:
            rows = (await db.execute(select(SessionRecord.session_id, SessionRecord.user_id)
                                     .where(self._LIVE, SessionRecord.updated_at
                                            < before.replace(tzinfo=None)))).all()
            return [tuple(r) for r in rows]

    async def session_ids(self) -> set[str]:
        async with self._session_factory() as db:
            return set((await db.execute(select(SessionRecord.session_id))).scalars())

    async def purge_session(self, session_id: str) -> None:
        async with self._session_factory() as db:
            await db.execute(delete(DashboardChart).where(DashboardChart.session_id == session_id))
            await db.commit()
            data = (await db.execute(select(SessionRecord.data).where(
                SessionRecord.session_id == session_id))).scalar()
            own = _own_upload(data) if data else None
            if own and ((await db.execute(select(DatasetVersionRow.id).where(
                    DatasetVersionRow.file_path == own[0]))).first() or (await db.execute(text(
                    "SELECT 1 FROM analysis_sessions WHERE session_id <> :sid AND dataset_id "
                    "IS NULL AND position(:needle in data) > 0 LIMIT 1"),
                    {"sid": session_id, "needle": json.dumps(own[0], ensure_ascii=False)})).first()):
                own = None   # a dataset's file, or another pre-5.6b thread still reads it
        delete_session_files(session_id)
        if own:
            _delete_upload(*own)
        async with self._session_factory() as db:   # the tombstone goes last
            await db.execute(delete(SessionRecord).where(SessionRecord.session_id == session_id))
            await db.commit()

    async def count_rows(self, *, session_id: str | None = None,
                         dataset_id: str | None = None) -> dict[str, int]:
        async with self._session_factory() as db:
            one = (await db.execute(text(
                "SELECT (SELECT count(*) FROM analysis_sessions WHERE session_id = :sid "
                "        OR dataset_id = :did),"
                "       (SELECT count(*) FROM dashboard_charts WHERE session_id = :sid),"
                "       (SELECT count(*) FROM datasets WHERE id = :did),"
                "       (SELECT count(*) FROM dataset_versions WHERE dataset_id = :did)"),
                {"sid": session_id, "did": dataset_id})).one()
        return dict(zip(("analysis_sessions", "dashboard_charts", "datasets",
                         "dataset_versions"), one))

    # ── Dashboard chart pinning ────────────────────────────────────────────────

    async def pin_chart(self, user_id: str, session_id: str, chart_data: dict) -> bool:
        """False (nothing changed) if the chart id is another user's pin."""
        from orchestrator.state import ChartConfig
        chart = ChartConfig.model_validate(chart_data)
        async with self._session_factory() as db:
            # BUG-28: Upsert to avoid duplicate primary key errors when re-pinning
            existing = await db.get(DashboardChart, chart.id)
            if existing and existing.user_id != user_id:
                return False
            if existing:
                existing.chart_data = chart.model_dump_json()
                existing.user_id = user_id
                existing.session_id = session_id
                existing.pinned_at = _naive_now()
            else:
                db.add(DashboardChart(
                    id=chart.id,
                    user_id=user_id,
                    session_id=session_id,
                    chart_data=chart.model_dump_json(),
                ))
            await db.commit()
            return True

    async def get_dashboard(self, user_id: str,
                            session_ids: set[str] | None = None) -> list[dict]:
        from orchestrator.state import ChartConfig
        q = (select(DashboardChart.chart_data)
             .join(SessionRecord, SessionRecord.session_id == DashboardChart.session_id)
             .where(DashboardChart.user_id == user_id, self._LIVE))
        if session_ids is not None:
            q = q.where(DashboardChart.session_id.in_(session_ids))
        async with self._session_factory() as db:
            rows = (await db.execute(q.order_by(DashboardChart.pinned_at.desc()))).scalars()
            return [ChartConfig.model_validate_json(c).model_dump() for c in rows]

    async def unpin_chart(self, chart_id: str, user_id: str) -> None:
        async with self._session_factory() as db:
            await db.execute(
                delete(DashboardChart)
                .where(DashboardChart.id == chart_id, DashboardChart.user_id == user_id)
            )
            await db.commit()

    async def get_latest_analysis(self, user_id: str) -> AnalysisSession | None:
        # Walks sessions newest-first and returns the first one with an
        # insight_report. We can't filter on the JSONB content portably across
        # SQLite/Postgres without dialect-specific operators, so we paginate.
        async with self._session_factory() as db:
            result = await db.execute(
                select(SessionRecord.data)
                .where(SessionRecord.user_id == user_id, self._LIVE)
                .order_by(SessionRecord.updated_at.desc())
                .limit(20)
            )
            for data in result.scalars():
                s = _load(data)
                if s.insight_report is not None:
                    return s
            return None

    # ── Datasets ───────────────────────────────────────────────────────────────

    @staticmethod
    def _version(r: DatasetVersionRow) -> DatasetVersion:
        return DatasetVersion(id=r.id, dataset_id=r.dataset_id, version=r.version,
                              content_hash=r.content_hash, file_path=r.file_path, rows=r.rows,
                              columns=json.loads(r.columns), created_at=r.created_at,
                              reader_version=r.reader_version)

    async def _datasets(self, db, where) -> list[Dataset]:
        rows = (await db.execute(select(DatasetRow).where(*where)
                                 .order_by(DatasetRow.created_at.desc()))).scalars().all()
        if not rows:
            return []
        versions = (await db.execute(
            select(DatasetVersionRow).where(DatasetVersionRow.dataset_id.in_([r.id for r in rows]))
            .order_by(DatasetVersionRow.version))).scalars().all()
        out = []
        for r in rows:
            cfg = ConnectorConfig.model_validate_json(r.config) if r.config else None
            out.append(Dataset(id=r.id, user_id=r.user_id, name=r.name, kind=r.kind,
                               created_at=r.created_at, config=_dec_config(cfg) if cfg else None,
                               versions=[self._version(v) for v in versions
                                         if v.dataset_id == r.id]))
        return out

    @staticmethod
    def _live_ds(user_id: str):
        return (DatasetRow.user_id == user_id, DatasetRow.deleted_at.is_(None))

    async def register_upload(self, user_id: str, *, name: str, content_hash: str,
                              columns: list[str], rows: int | None,
                              write_file: Callable[[], str], reader_version: int,
                              dataset_id: str | None = None,
                              ) -> tuple[Dataset, DatasetVersion, str] | None:
        async with self._session_factory() as db:
            # One upload per user at a time: two identical uploads can't make two versions.
            await db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"),
                             {"k": f"upload:{user_id}"})
            live = await self._datasets(db, self._live_ds(user_id))
            if _dedup_scope(live, dataset_id) is None:
                return None
            if placed := await _existing(live, dataset_id, content_hash, write_file):
                if _restamp(placed[1], reader_version, columns, rows):   # under the lock
                    await self._write_stamp(db, placed[1])
                return placed
            by_id = {d.id: d for d in live}
            target = by_id.get(dataset_id) if dataset_id else next(
                (d for d in live if d.kind == "upload" and d.name.lower() == name.lower()
                 and d.latest and _same_columns(d.latest.columns, columns)), None)
            path = await asyncio.to_thread(write_file)   # up to 50 MB: off the event loop
            try:
                if target is None:
                    target = Dataset(id=str(uuid.uuid4()), user_id=user_id, name=name,
                                     kind="upload", created_at=_now())
                    db.add(DatasetRow(id=target.id, user_id=user_id, name=name, kind="upload",
                                      created_at=target.created_at))
                    status = "new_dataset"
                else:
                    status = "new_version"
                v = DatasetVersion(id=str(uuid.uuid4()), dataset_id=target.id,
                                   version=(target.latest.version if target.latest else 0) + 1,
                                   content_hash=content_hash, file_path=path, rows=rows,
                                   columns=list(columns), created_at=_now(),
                                   reader_version=reader_version)
                db.add(DatasetVersionRow(id=v.id, dataset_id=v.dataset_id, user_id=user_id,
                                         version=v.version, content_hash=content_hash,
                                         file_path=path, rows=rows, columns=json.dumps(columns),
                                         created_at=v.created_at, reader_version=reader_version))
                await db.commit()
            except Exception:
                _delete_upload(path, user_id)   # never leave a file no row points at
                raise
            target.versions.append(v)
            return target, v, status

    @staticmethod
    async def _write_stamp(db, v: DatasetVersion) -> None:
        """_restamp's change, in the caller's transaction (its lock held until this commit)."""
        await db.execute(update(DatasetVersionRow).where(DatasetVersionRow.id == v.id).values(
            reader_version=v.reader_version, columns=json.dumps(v.columns), rows=v.rows))
        await db.commit()

    async def existing_upload(self, user_id: str, *, content_hash: str, reader_version: int,
                              dataset_id: str | None = None,
                              ) -> tuple[Dataset, DatasetVersion, str] | None:
        """register_upload's "existing", asked by hash before the file is read (U21), for bytes
        `reader_version` read (1b-3d-3). Outside the upload lock: a dataset deleted meanwhile
        can still answer "existing" once (accepted: a re-upload makes it again), but its file is
        never written back; register_upload re-checks under the lock."""
        async with self._session_factory() as db:
            live = await self._datasets(db, self._live_ds(user_id))
        return _existing_unlocked(live, dataset_id, content_hash, reader_version)

    async def ensure_live_dataset(self, user_id: str, name: str,
                                  config: ConnectorConfig) -> Dataset:
        key = conn_key(config)
        enc = _enc_config(config).model_dump_json()
        async with self._session_factory() as db:
            await db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"),
                             {"k": f"live:{user_id}:{key}"})
            found = await self._datasets(db, (*self._live_ds(user_id), DatasetRow.conn_key == key))
            if found:
                await db.execute(update(DatasetRow).where(DatasetRow.id == found[0].id)
                                 .values(config=enc))
                await db.commit()
                return found[0]
            ds = Dataset(id=str(uuid.uuid4()), user_id=user_id, name=name, kind="live",
                         created_at=_now(), config=config)
            db.add(DatasetRow(id=ds.id, user_id=user_id, name=name, kind="live", conn_key=key,
                              config=enc, created_at=ds.created_at))
            await db.commit()
            return ds

    async def get_dataset(self, dataset_id: str, user_id: str) -> Dataset | None:
        async with self._session_factory() as db:
            found = await self._datasets(db, (*self._live_ds(user_id), DatasetRow.id == dataset_id))
            return found[0] if found else None

    async def get_version(self, version_id: str,
                          user_id: str) -> tuple[Dataset, DatasetVersion] | None:
        async with self._session_factory() as db:
            vrow = await db.get(DatasetVersionRow, version_id)
        if vrow is None or vrow.user_id != user_id:
            return None
        ds = await self.get_dataset(vrow.dataset_id, user_id)
        if ds is None:
            return None
        return ds, next(v for v in ds.versions if v.id == version_id)

    async def version_by_path(self, file_path: str,
                              user_id: str) -> tuple[Dataset | None, DatasetVersion] | None:
        async with self._session_factory() as db:
            vrow = (await db.execute(select(DatasetVersionRow).where(
                DatasetVersionRow.file_path == file_path,
                DatasetVersionRow.user_id == user_id))).scalars().first()
        if vrow is None:
            return None
        return await self.get_dataset(vrow.dataset_id, user_id), self._version(vrow)

    async def list_datasets(self, user_id: str) -> list[tuple[Dataset, int]]:
        async with self._session_factory() as db:
            found = await self._datasets(db, self._live_ds(user_id))
            counts = dict((await db.execute(text(
                "SELECT dataset_id, count(*) FROM analysis_sessions WHERE user_id = :uid "
                "AND deleted_at IS NULL AND dataset_id IS NOT NULL GROUP BY dataset_id"),
                {"uid": user_id})).all())
        return [(d, counts.get(d.id, 0)) for d in found]

    async def rename_dataset(self, dataset_id: str, user_id: str, name: str) -> bool:
        async with self._session_factory() as db:
            done = await db.execute(update(DatasetRow).where(
                DatasetRow.id == dataset_id, *self._live_ds(user_id)).values(name=name))
            await db.commit()
            return done.rowcount == 1

    async def split_version(self, version_id: str, user_id: str) -> Dataset | None:
        got = await self.get_version(version_id, user_id)
        if got is None:
            return None
        ds, v = got
        async with self._session_factory() as db:
            # The row lock makes a thread being created on this version (create() holds a share
            # lock on it) finish first, so the count below sees it.
            await db.execute(text("SELECT 1 FROM dataset_versions WHERE id = :v FOR UPDATE"),
                             {"v": version_id})
            used = (await db.execute(text(
                "SELECT count(*) FROM analysis_sessions WHERE dataset_version_id = :v"),
                {"v": version_id})).scalar_one()
            if v.version == 1 or used:
                raise DatasetConflict(version_id)
            new = Dataset(id=str(uuid.uuid4()), user_id=user_id, name=ds.name, kind="upload",
                          created_at=_now())
            db.add(DatasetRow(id=new.id, user_id=user_id, name=ds.name, kind="upload",
                              created_at=new.created_at))
            await db.flush()
            await db.execute(update(DatasetVersionRow).where(DatasetVersionRow.id == version_id)
                             .values(dataset_id=new.id, version=1))
            await db.commit()
        return await self.get_dataset(new.id, user_id)

    async def tombstone_dataset(self, dataset_id: str, user_id: str) -> list[str] | None:
        now = _now()
        async with self._session_factory() as db:
            # Not while an upload of this user is being placed (it may be placing it here).
            await db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"),
                             {"k": f"upload:{user_id}"})
            done = await db.execute(update(DatasetRow).where(
                DatasetRow.id == dataset_id, *self._live_ds(user_id)).values(deleted_at=now))
            if done.rowcount != 1:
                return None
            sids = (await db.execute(
                update(SessionRecord).where(SessionRecord.dataset_id == dataset_id, self._LIVE)
                .values(deleted_at=now, updated_at=SessionRecord.updated_at)
                .returning(SessionRecord.session_id))).scalars().all()
            await db.commit()
            return list(sids)

    async def tombstoned_datasets(self) -> list[tuple[str, str]]:
        async with self._session_factory() as db:
            rows = (await db.execute(select(DatasetRow.id, DatasetRow.user_id)
                                     .where(DatasetRow.deleted_at.is_not(None)))).all()
            return [tuple(r) for r in rows]

    async def idle_datasets(self, before: datetime) -> list[tuple[str, str]]:
        async with self._session_factory() as db:
            rows = (await db.execute(text(
                "SELECT d.id, d.user_id FROM datasets d WHERE d.deleted_at IS NULL "
                "AND d.kind <> 'import' "   # an import's table lives as long as its import
                "AND coalesce((SELECT max(v.created_at) FROM dataset_versions v "
                "              WHERE v.dataset_id = d.id), d.created_at) < :before "
                "AND NOT EXISTS (SELECT 1 FROM analysis_sessions s WHERE s.dataset_id = d.id)"),
                {"before": before})).all()
            return [tuple(r) for r in rows]

    async def tombstone_threads_of(self, dataset_id: str) -> list[str]:
        async with self._session_factory() as db:
            sids = (await db.execute(
                update(SessionRecord).where(SessionRecord.dataset_id == dataset_id, self._LIVE)
                .values(deleted_at=_now(), updated_at=SessionRecord.updated_at)
                .returning(SessionRecord.session_id))).scalars().all()
            await db.commit()
            return list(sids)

    async def upload_paths(self) -> set[str]:
        async with self._session_factory() as db:
            versions = set((await db.execute(select(DatasetVersionRow.file_path))).scalars())
            legacy = (await db.execute(select(SessionRecord.data).where(
                SessionRecord.dataset_id.is_(None)))).scalars()
            return {p for p in versions if p} | {own[0] for d in legacy if (own := _own_upload(d))}

    async def purge_dataset(self, dataset_id: str) -> bool:
        async with self._session_factory() as db:
            if (await db.execute(text(
                    "SELECT count(*) FROM analysis_sessions WHERE dataset_id = :d"),
                    {"d": dataset_id})).scalar_one():
                return False
            versions = (await db.execute(select(DatasetVersionRow).where(
                DatasetVersionRow.dataset_id == dataset_id))).scalars().all()
        for v in versions:   # files first: a crash here leaves rows that the next sweep retries
            _delete_upload(v.file_path, v.user_id)
        async with self._session_factory() as db:
            await db.execute(delete(DatasetVersionRow).where(
                DatasetVersionRow.dataset_id == dataset_id))
            await db.execute(delete(DatasetRow).where(DatasetRow.id == dataset_id))
            await db.commit()
        return True

    # ── SaaS imports ─────────────────────────────────────────────────────────────

    @staticmethod
    def _live_import(import_id: str, user_id: str | None = None):
        where = [ImportRow.id == import_id, ImportRow.deleted_at.is_(None)]
        return where + ([ImportRow.user_id == user_id] if user_id else [])

    async def _locked_import(self, db, import_id: str,
                             user_id: str | None = None) -> ImportRow | None:
        """The row under its lock for the transaction: one decision at a time (claim_verdict)."""
        return (await db.execute(select(ImportRow).where(*self._live_import(import_id, user_id))
                                 .with_for_update())).scalars().first()

    async def create_import(self, user_id: str, *, vendor: str, account: str, test_mode: bool,
                            secrets: dict, tables: dict[str, str],
                            window_from: str | None = None) -> ImportRecord:
        now = _now()
        ids = {t: str(uuid.uuid4()) for t in tables}
        row = ImportRow(id=str(uuid.uuid4()), user_id=user_id, vendor=vendor, account=account,
                        test_mode=test_mode, secrets=_enc_secrets(secrets), tables=json.dumps(ids),
                        window_from=window_from, state="idle", attempts=0, status="{}",
                        created_at=now)
        async with self._session_factory() as db:
            for t, label in tables.items():
                db.add(DatasetRow(id=ids[t], user_id=user_id, name=label, kind="import",
                                  created_at=now))
            db.add(row)
            await db.commit()
        return _import(row)

    async def get_import(self, import_id: str, user_id: str) -> ImportRecord | None:
        async with self._session_factory() as db:
            row = (await db.execute(select(ImportRow).where(
                *self._live_import(import_id, user_id)))).scalars().first()
        return _import(row) if row else None

    async def list_imports(self, user_id: str) -> list[ImportRecord]:
        async with self._session_factory() as db:
            rows = (await db.execute(select(ImportRow).where(
                ImportRow.user_id == user_id, ImportRow.deleted_at.is_(None))
                .order_by(ImportRow.created_at.desc()))).scalars().all()
        return [_import(r) for r in rows]

    async def claim_refresh(self, import_id: str, user_id: str, token: str,
                            now: datetime) -> str | None:
        async with self._session_factory() as db:
            row = await self._locked_import(db, import_id, user_id)
            if row is None:
                return None
            verdict = claim_verdict(_import(row), now)
            if verdict == "claimed":
                for k, v in _claimed(_import(row), token, now).items():
                    setattr(row, k, json.dumps(v) if k == "progress" and v else v)
                await db.commit()
            return verdict

    async def save_refresh(self, import_id: str, token: str, *, status: dict | None = None,
                           progress: dict | None = None, state: str | None = None,
                           now: datetime | None = None,
                           started_at: datetime | None = None) -> bool:
        async with self._session_factory() as db:
            row = await self._locked_import(db, import_id)
            if row is None or row.owner != token:
                return False
            if started_at is not None:
                row.started_at = started_at
            if status is not None:
                row.status = json.dumps(status)
            if progress is not None:
                row.progress = json.dumps(progress)
            if state is not None:
                row.state, row.owner, row.progress = state, None, None
                if state == "idle":
                    row.last_success_at = now
            await db.commit()
            return True

    async def end_interrupted_refreshes(self, now: datetime) -> int:
        """At the API's start: every refresh still "refreshing" belonged to a process that died
        (one API process runs refreshes: Dockerfile, tests/test_rate_limits.py), so each ends as
        interrupted now (`_interrupted_end`), the rows locked for the one transaction."""
        async with self._session_factory() as db:
            rows = (await db.execute(select(ImportRow).where(
                ImportRow.state == "refreshing", ImportRow.deleted_at.is_(None))
                .with_for_update())).scalars().all()
            for row in rows:
                fields = _interrupted_end(json.loads(row.tables), json.loads(row.status),
                                          row.started_at, now)
                fields["status"] = json.dumps(fields["status"])
                for k, v in fields.items():
                    setattr(row, k, v)
            await db.commit()
        return len(rows)

    async def replace_import_key(self, import_id: str, user_id: str, *, secrets: dict,
                                 account: str, test_mode: bool) -> bool:
        async with self._session_factory() as db:
            row = await self._locked_import(db, import_id, user_id)
            if row is None:
                return False
            fields = _rekeyed(_import(row), secrets)
            if "status" in fields:
                fields["status"] = json.dumps(fields["status"])
            for k, v in {**fields, "secrets": _enc_secrets(secrets), "account": account,
                         "test_mode": test_mode}.items():
                setattr(row, k, v)
            await db.commit()
            return True

    async def set_import_window(self, import_id: str, user_id: str,
                                window_from: str | None) -> bool:
        async with self._session_factory() as db:
            done = await db.execute(update(ImportRow).where(*self._live_import(import_id, user_id))
                                    .values(window_from=window_from))
            await db.commit()
            return done.rowcount == 1

    async def purge_imports(self, before: datetime) -> None:
        async with self._session_factory() as db:
            await db.execute(delete(ImportRow).where(ImportRow.deleted_at < before))
            await db.commit()

    async def delete_import(self, import_id: str, user_id: str, with_tables: bool) -> bool:
        async with self._session_factory() as db:
            tables = (await db.execute(
                update(ImportRow).where(*self._live_import(import_id, user_id))
                .values(deleted_at=_now(), secrets=_enc_secrets({}),   # the key goes now
                        owner=None)   # a running refresh stops at its next write
                .returning(ImportRow.tables))).scalars().first()
            if tables is not None and not with_tables:   # kept: ordinary datasets from now on
                await db.execute(update(DatasetRow).where(
                    DatasetRow.id.in_(list(json.loads(tables).values())),
                    DatasetRow.user_id == user_id).values(kind="upload"))
            await db.commit()
        if tables is None:
            return False
        for did in json.loads(tables).values() if with_tables else ():
            await self.tombstone_dataset(did, user_id)
        return True

    async def add_import_version(self, user_id: str, dataset_id: str, *, content_hash: str,
                                 columns: list[str], rows: int | None,
                                 write_file: Callable[[], str], reader_version: int
                                 ) -> tuple[DatasetVersion, str] | None:
        async with self._session_factory() as db:
            versions = await self._import_versions(db, user_id, dataset_id, lock=True)
            if versions is None:
                return None
            if _latest_is(versions, content_hash):
                if _restamp(versions[-1], reader_version, columns, rows):   # the row still locked
                    await self._write_stamp(db, versions[-1])
                return versions[-1], "unchanged"
            path = await asyncio.to_thread(write_file)
            try:
                v = DatasetVersion(id=str(uuid.uuid4()), dataset_id=dataset_id,
                                   version=_next_version(versions),
                                   content_hash=_version_hash(versions, content_hash),
                                   file_path=path, rows=rows, columns=list(columns),
                                   created_at=_now(), reader_version=reader_version)
                db.add(DatasetVersionRow(id=v.id, dataset_id=dataset_id, user_id=user_id,
                                         version=v.version, content_hash=v.content_hash,
                                         file_path=path, rows=rows, columns=json.dumps(columns),
                                         created_at=v.created_at,
                                         reader_version=reader_version))
                await db.commit()
            except Exception:
                _delete_upload(path, user_id)   # never a file no row points at
                raise
            return v, "new_version"

    async def _import_versions(self, db, user_id: str, dataset_id: str, *,
                               lock: bool) -> list[DatasetVersion] | None:
        """The versions of this user's live import dataset, oldest first (None: not one);
        `lock`: its row held for update until the transaction ends (a delete waits)."""
        query = select(DatasetRow).where(DatasetRow.id == dataset_id, DatasetRow.kind == "import",
                                         *self._live_ds(user_id))
        if (await db.execute(query.with_for_update() if lock else query)).scalars().first() \
                is None:
            return None
        return [self._version(v) for v in (await db.execute(
            select(DatasetVersionRow).where(DatasetVersionRow.dataset_id == dataset_id)
            .order_by(DatasetVersionRow.version))).scalars().all()]

    async def import_unchanged(self, user_id: str, dataset_id: str, *, content_hash: str,
                               reader_version: int) -> bool:
        async with self._session_factory() as db:
            versions = await self._import_versions(db, user_id, dataset_id, lock=False)
        return versions is not None and _unchanged(versions, content_hash, reader_version)
