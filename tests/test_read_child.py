"""The reader's child (6c-fixes-1a-r2a, P58-39): every read of untrusted bytes runs in a forkserver
child whose memory and CPU the OS bounds, and anything the child can't finish is a refusal. The
mapping (`_outcome`) is tested here in process; the child itself with injected targets (an abort, a
segfault, a hang, our own bug), so a fixed pyarrow can't hide a broken path. The limits themselves
hold only on Linux (macOS enforces no RLIMIT_DATA or RLIMIT_CPU: measured on Darwin 25)."""
from __future__ import annotations

import ctypes
import os
import pickle
import signal
import sys
import threading
import time
from pathlib import Path

import pandas as pd
import pytest

from agents.errors import IngestionError
from connectors import csv_connector as cc
from connectors.base import JsonTooLarge

LINUX = pytest.mark.skipif(sys.platform != "linux",
                           reason="macOS enforces no RLIMIT_DATA or RLIMIT_CPU (Darwin 25, measured)")
GIB = 2**30
LIMITS = (int(2.5 * GIB), 30)


# ── targets the child runs instead of the reader (module level: the forkserver imports them) ────

def _abort(content, suffix):
    os.abort()


def _segfault(content, suffix):
    ctypes.string_at(0)


def _hang(content, suffix):
    time.sleep(60)


def _our_bug(content, suffix):
    raise KeyError("a bug of ours")


def _refuse(content, suffix):
    raise IngestionError("too many cells", "The file has too many cells.")


def _wide(content, suffix):
    return pd.DataFrame({"a": ["x" * 1000] * 5000, "b": range(5000)}), {"format": "csv"}


def _allocate(content, suffix):
    return bytearray(4 * GIB), {}


def _spin(content, suffix):
    while True:
        pass


# ── _outcome: what each way a child ends says (pure, in process) ───────────────────────────────

def _words(exc: IngestionError) -> str:
    return exc.user_message


def test_a_read_comes_back_as_it_was_read():
    df = pd.DataFrame({"a": [1]})
    got = cc._outcome(0, ("ok", df, {"format": "csv"}, 10, 0.1), False, LIMITS)
    assert got[0] is df and got[1] == {"format": "csv"}


def test_the_childs_own_refusal_keeps_its_reason_and_words():
    with pytest.raises(IngestionError) as e:
        cc._outcome(0, ("refused", "too many cells", "Too many cells.", 100 * 2**20, 0.1), False,
                    LIMITS)
    assert (e.value.detail, e.value.user_message) == ("too many cells", "Too many cells.")


@pytest.mark.parametrize(("exitcode", "payload", "killed"), [
    (0, ("memory", None, None, 2 * GIB, 3.0), False),          # MemoryError in the child
    (0, ("refused", "excel: XMLSyntaxError", "x", int(0.9 * 2.5 * GIB), 3.0), False),  # lxml's OOM
    (-signal.SIGSEGV, None, False),   # pandas' C tokenizer on a failed malloc (debate, measured)
    (-signal.SIGBUS, None, False),
    (-signal.SIGKILL, None, False),   # a kill we didn't send: the OOM killer
])
def test_running_out_of_memory_says_so_in_memory_words(exitcode, payload, killed):
    with pytest.raises(IngestionError) as e:
        cc._outcome(exitcode, payload, killed, LIMITS)
    assert e.value.detail == "read memory"
    assert "more memory to read than an upload may use (2.5 GB)" in _words(e.value)


def test_a_refusal_well_under_the_limit_keeps_its_own_words():
    with pytest.raises(IngestionError) as e:
        cc._outcome(0, ("refused", "excel: XMLSyntaxError", "Not a table.", int(0.5 * 2.5 * GIB),
                        1.0), False, LIMITS)
    assert e.value.user_message == "Not a table."


@pytest.mark.parametrize(("exitcode", "killed"), [(-signal.SIGXCPU, False), (-signal.SIGKILL, True)])
def test_running_out_of_time_says_so_in_time_words(exitcode, killed):
    with pytest.raises(IngestionError) as e:
        cc._outcome(exitcode, None, killed, LIMITS)
    assert e.value.detail == "read time"
    assert "took longer than 30 seconds" in _words(e.value)


def test_an_abort_is_a_file_that_cant_be_read():
    with pytest.raises(IngestionError) as e:
        cc._outcome(-signal.SIGABRT, None, False, LIMITS)
    assert e.value.user_message == cc._NOT_A_TABLE


@pytest.mark.parametrize(("exitcode", "payload"), [
    (0, ("bug", "Traceback: KeyError", None, 1, 0.1)),
    (0, None),   # ended without a word: never said as the file's fault
])
def test_our_own_bug_is_a_bug_never_the_files_fault(exitcode, payload):
    with pytest.raises(RuntimeError):
        cc._outcome(exitcode, payload, False, LIMITS)


@pytest.mark.parametrize("exc", [
    IngestionError("too many cells", "The file has too many cells."),
    IngestionError("json", cc._NOT_RECORDS),
])
def test_every_refusal_crosses_the_pipe_as_plain_values(exc):
    """IngestionError itself doesn't unpickle (its __init__ takes two arguments: red team)."""
    payload = ("refused", exc.detail, exc.user_message, 1, 0.1)
    with pytest.raises(IngestionError) as e:
        cc._outcome(0, pickle.loads(pickle.dumps(payload)), False, LIMITS)
    assert (e.value.detail, e.value.user_message) == (exc.detail, exc.user_message)
    assert JsonTooLarge  # its own type never crosses: _read_bytes says it as an IngestionError


# ── the child, end to end ──────────────────────────────────────────────────────────────────────

def test_a_file_reads_through_the_child():
    df, info = cc.read_untrusted(b"a,b\n1,2\n3,4\n", ".csv", frame=True)
    assert df.to_dict("list") == {"a": [1, 3], "b": [2, 4]} and info["format"] == "csv"


def test_a_versions_check_gets_columns_and_rows_never_the_frame():
    (columns, rows), _ = cc.read_untrusted(b"a,b\n1,2\n3,4\n", ".csv", frame=False)
    assert (columns, rows) == (["a", "b"], 2)


def test_the_childs_refusal_reaches_the_caller():
    with pytest.raises(IngestionError) as e:
        cc.read_untrusted(b"x", ".csv", frame=True, _target=_refuse)
    assert e.value.user_message == "The file has too many cells."


@pytest.mark.parametrize("target", [_abort, _segfault])
def test_a_crashing_parser_is_refused_and_the_caller_lives_without_a_core_file(target):
    before = set(Path.cwd().glob("core*"))
    with pytest.raises(IngestionError):
        cc.read_untrusted(b"x", ".parquet", frame=True, _target=target)
    assert set(Path.cwd().glob("core*")) == before


def test_pyarrows_own_abort_on_a_crafted_parquet_is_refused():
    """R5: a byte-flipped parquet (fuzz seed 2) ended the API process in pyarrow's C++
    (`Definition level histogram size mismatch`, exit 134)."""
    content = (Path(__file__).parent / "fixtures" / "parquet_abort.parquet").read_bytes()
    with pytest.raises(IngestionError):
        cc.read_untrusted(content, ".parquet", frame=True)


def test_a_read_past_the_wall_clock_is_killed(monkeypatch):
    monkeypatch.setattr(cc, "_READ_WALL", 1)
    t = time.monotonic()
    with pytest.raises(IngestionError) as e:
        cc.read_untrusted(b"x", ".csv", frame=True, _target=_hang)
    assert e.value.detail == "read time" and time.monotonic() - t < 30


def test_our_bug_in_the_child_is_raised_as_a_bug():
    with pytest.raises(RuntimeError, match="a bug of ours"):
        cc.read_untrusted(b"x", ".csv", frame=True, _target=_our_bug)


def test_a_result_past_its_cap_is_refused_before_it_is_unpickled(monkeypatch):
    monkeypatch.setattr(cc, "_MAX_RESULT", 2**20)
    with pytest.raises(IngestionError) as e:
        cc.read_untrusted(b"x", ".csv", frame=True, _target=_wide)
    assert e.value.detail == "read memory"


def test_a_read_waits_for_the_slot_then_says_busy(monkeypatch):
    slot = threading.BoundedSemaphore(1)
    slot.acquire()
    monkeypatch.setattr(cc, "_SLOT", slot)
    monkeypatch.setattr(cc, "_SLOT_WAIT", 0.2)
    with pytest.raises(IngestionError) as e:
        cc.read_untrusted(b"a\n1\n", ".csv", frame=True)
    assert e.value.detail == "reader busy"


# ── every caller reads through the child (R5 at each: before r2a it ended the process) ─────────

ABORTS = Path(__file__).parent / "fixtures" / "parquet_abort.parquet"


async def test_an_upload_that_crashes_the_parser_is_refused_and_the_api_lives(monkeypatch):
    from cryptography.fernet import Fernet

    from api.config import settings
    from api.rate_limit import limiter
    from orchestrator.runner import in_memory_deps
    from tests.test_workspace_api import _client
    monkeypatch.setattr(settings, "encryption_key", Fernet.generate_key().decode())
    limiter.reset()
    async with _client(in_memory_deps()) as client:
        r = await client.post("/connectors/upload",
                              files={"file": ("x.parquet", ABORTS.read_bytes(), "application/octet-stream")})
    assert r.status_code == 400 and r.json()["detail"] == cc._NOT_A_TABLE


async def test_a_runs_reread_that_crashes_the_parser_is_refused(tmp_path, monkeypatch):
    from orchestrator.state import ConnectorConfig, ConnectorType
    monkeypatch.setattr(cc, "_UPLOADS_DIR", tmp_path.resolve())
    (tmp_path / "x.parquet").write_bytes(ABORTS.read_bytes())
    conn = cc.CSVConnector(ConnectorConfig(type=ConnectorType.CSV, file_path=str(tmp_path / "x.parquet")))
    with pytest.raises(IngestionError) as e:
        await conn._read()
    assert e.value.user_message == cc._NOT_A_TABLE


@LINUX
@pytest.mark.xdist_group("at_cap")
def test_memory_past_the_limit_is_refused_in_memory_words():
    with pytest.raises(IngestionError) as e:
        cc.read_untrusted(b"x", ".csv", frame=True, _target=_allocate)
    assert e.value.detail == "read memory"


@LINUX
def test_cpu_past_the_limit_is_refused_in_time_words(monkeypatch):
    monkeypatch.setattr(cc, "_READ_CPU", 1)
    with pytest.raises(IngestionError) as e:
        cc.read_untrusted(b"x", ".csv", frame=True, _target=_spin)
    assert e.value.detail == "read time"
