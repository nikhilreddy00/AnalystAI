"""Filesystem layer for per-session binary artifacts (the cleaned DataFrame).

Metadata + the full AnalysisSession JSON keeps living in SessionStore.
Only the parquet bytes live here, keyed by session_id under SESSION_DATA_DIR.
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from api.config import settings

# Resolved once at import; tests must monkeypatch _DATA_DIR directly,
# not via the SESSION_DATA_DIR env var (which is read at module-load time).
_DATA_DIR: Path = Path(settings.session_data_dir).resolve()
_PARQUET_NAME = "cleaned_data.parquet"


def session_dir(session_id: str) -> Path:
    d = _DATA_DIR / session_id
    d.mkdir(parents=True, exist_ok=True)
    return d


def write_cleaned_parquet(session_id: str, df_parquet_bytes: bytes) -> str:
    """Atomic write of parquet bytes for a session. Returns the absolute path."""
    d = session_dir(session_id)
    final = d / _PARQUET_NAME
    tmp = d / f"{_PARQUET_NAME}.tmp"
    try:
        tmp.write_bytes(df_parquet_bytes)
        os.replace(tmp, final)
    finally:
        # Clean up the staging file if os.replace failed (e.g. cross-device rename).
        tmp.unlink(missing_ok=True)
    return str(final.resolve())


def read_cleaned_parquet(session_id: str) -> bytes | None:
    path = _DATA_DIR / session_id / _PARQUET_NAME
    if not path.is_file():
        return None
    return path.read_bytes()


def parquet_file(content: bytes, **kw) -> pq.ParquetFile:
    """Parquet bytes, for the footer and schema; read data with read_arrow or read_frame, never
    pandas' `read_parquet` (it starts Arrow's pools even with use_threads=False). An Arrow pool thread
    left holding Python memory takes the GIL as the interpreter exits; Python 3.11 ends it with
    pthread_exit, which aborts through C++: "terminate called without an active exception"
    (CI 5.8c; CPython gh-87135). Every read of parquet bytes goes through here or read_frame."""
    return pq.ParquetFile(pa.BufferReader(content), pre_buffer=False, **kw)


def read_arrow(content: bytes, columns: list[str] | None = None, **kw) -> pa.Table:
    """Parquet bytes as an Arrow table, read on the calling thread (parquet_file)."""
    return parquet_file(content, **kw).read(columns=columns, use_threads=False)


def read_frame(content: bytes, columns: list[str] | None = None) -> pd.DataFrame:
    """Parquet bytes as pandas reads them (pandas' own conversion is a plain to_pandas), no
    Arrow thread started (parquet_file)."""
    return read_arrow(content, columns).to_pandas(use_threads=False)


def delete_session_files(session_id: str) -> None:
    """Remove the per-session directory if it exists. Idempotent.
    Handles symlinks safely: unlinks the link itself, does not follow it.
    """
    d = _DATA_DIR / session_id
    if d.is_symlink():
        d.unlink()
    elif d.is_dir():
        shutil.rmtree(d, ignore_errors=True)
