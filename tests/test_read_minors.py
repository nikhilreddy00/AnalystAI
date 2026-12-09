"""1a-r2a's re-review minors, closed in 6c-fixes-1b-2 (baseline → "Part 6c-fixes-1a round 2" →
Minors). Each red on 4c1c766."""
from __future__ import annotations

import errno
import logging
import os
import signal

import pandas as pd
import pytest

from agents.errors import IngestionError
from connectors import csv_connector as cc

LIMITS = (int(2.5 * 2**30), 30)


def _stopped(content, suffix):   # a deploy's SIGTERM mid-read
    os.kill(os.getpid(), signal.SIGTERM)


class _NoSpace:
    def __reduce__(self):   # the result's write runs out of disk
        raise OSError(errno.ENOSPC, "No space left on device")


def _disk_full(content, suffix):
    return _NoSpace(), {}


def _big_result(content, suffix):
    return b"x" * (8 * 2**20), {}


async def test_a_requests_read_the_server_stopped_is_try_again_never_the_files_fault():
    """It was an upload's 400 and chat's 409 ("can't be read"): now a 503 with Retry-After."""
    cc.reading_for.set(("u1", True))
    with pytest.raises(cc.ReaderBusy) as e:
        await cc.read_untrusted(b"a\n1\n", ".csv", _target=_stopped)
    assert e.value.detail == "read interrupted" and "Try again" in e.value.user_message


async def test_a_background_read_the_server_stopped_stays_a_retryable_refusal():
    """A run's read: the runner says it as a failure a retry can mend."""
    cc.reading_for.set(("u1", False))
    with pytest.raises(IngestionError) as e:
        await cc.read_untrusted(b"a\n1\n", ".csv", _target=_stopped)
    assert e.value.detail == "read interrupted" and e.value.retryable


async def test_a_full_disk_is_the_servers_to_fix_never_our_bug():
    """ENOSPC writing the result was raised in the child: "ended without a result", a bug."""
    cc.reading_for.set(("u1", False))
    with pytest.raises(IngestionError) as e:
        await cc.read_untrusted(b"a\n1\n", ".csv", _target=_disk_full)
    assert e.value.detail == "read disk full" and e.value.retryable
    assert "disk space" in e.value.user_message


def test_a_sheet_too_big_is_made_smaller_never_saved_as_csv_and_uploaded():
    with pytest.raises(IngestionError) as e:
        cc._outcome(None and 0, ("memory", None, None, 0, None), False, LIMITS, cc.SHEET_ADVICE)
    assert "Make the sheet smaller" in e.value.user_message
    assert "upload" not in e.value.user_message.lower()


async def test_the_sheets_connector_reads_with_the_sheets_advice(monkeypatch):
    from connectors import sheets_connector as sc
    from orchestrator.state import ConnectorConfig, ConnectorType
    seen = {}

    async def read(content, suffix, **kw):
        seen.update(kw)
        return pd.DataFrame({"a": [1]}), {"format": "csv"}
    monkeypatch.setattr(sc, "read_untrusted", read)
    book = type("B", (), {"sheet1": type("S", (), {"get_all_values": lambda self: [["a"], ["1"]]})()})
    monkeypatch.setattr(sc.SheetsConnector, "_client",
                        lambda self: type("C", (), {"open_by_key": lambda s, k: book})())
    conn = sc.SheetsConnector(ConnectorConfig(type=ConnectorType.SHEETS, spreadsheet_id="x",
                                              service_account_json="{}"))
    await conn._read()
    assert seen == {"advice": cc.SHEET_ADVICE}


def test_a_result_past_its_cap_says_the_cap_never_memory():
    with pytest.raises(IngestionError) as e:
        cc._outcome(0, ("too large", None, None, 10 * 2**20, None), False, LIMITS)
    assert e.value.detail == "read result too large"
    assert "512 MB of data" in e.value.user_message and "memory" not in e.value.user_message


async def test_a_result_past_its_cap_logs_its_peak_and_the_cap(monkeypatch, caplog):
    """It logged "peak unknown, result 0 MB" (the child's truncated word)."""
    monkeypatch.setattr(cc, "_MAX_RESULT", 2**20)
    with caplog.at_level(logging.INFO, logger=cc.__name__), pytest.raises(IngestionError):
        await cc.read_untrusted(b"x", ".csv", _target=_big_result)
    line = next(r.getMessage() for r in caplog.records if "file read refused" in r.getMessage())
    assert "peak unknown" not in line and "result past 1 MB" in line


def _hard(monkeypatch, which: str, hard: int):
    import resource
    real = resource.getrlimit
    monkeypatch.setattr(resource, "getrlimit", lambda r: (hard, hard)
                        if r == getattr(resource, which) else real(r))


def test_a_hosts_hard_cpu_limit_leaves_a_second_for_sigxcpu(monkeypatch):
    """At soft = hard the kernel's SIGKILL came with SIGXCPU: a time overrun said as memory."""
    _hard(monkeypatch, "RLIMIT_CPU", 20)
    assert cc._limits()[1] == 19


def test_a_hosts_hard_file_size_limit_clamps_the_result_and_is_said_at_start(monkeypatch, caplog):
    """The child's FSIZE soft limit above a lower hard one failed setrlimit: no bound at all."""
    _hard(monkeypatch, "RLIMIT_FSIZE", 100 * 2**20)
    assert cc._result_cap() == 100 * 2**20 - 1
    monkeypatch.setattr(cc.sys, "platform", "linux")
    monkeypatch.setattr(cc, "_limits", lambda: (cc._READ_DATA, cc._READ_CPU))
    with caplog.at_level(logging.WARNING, logger=cc.__name__):
        cc.start_reader()
    assert "a 99 MB result" in caplog.text
