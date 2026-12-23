"""1a-r2a's re-review minors, closed in 6c-fixes-1b-2 (baseline → "Part 6c-fixes-1a round 2" →
Minors). Each red on 4c1c766."""
from __future__ import annotations

import errno
import logging
import os
import signal
import sys
from pathlib import Path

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


# ── 1b-3d-2: 1b-3c's gated follow-ups ────────────────────────────────────────────────────────

def _no_descriptors(content, suffix):   # the host's file table full (ENFILE), mid-read
    raise OSError(errno.ENFILE, "Too many open files in system")


def _stale(content, suffix):   # a stale NFS handle: the kernel retried once, still stale
    raise OSError(errno.ESTALE, "Stale file handle")


async def test_a_full_file_table_is_try_again_and_a_stale_handle_stays_our_bug():
    """1b-3c follow-up: ENFILE (the host's table full, freed as other processes close) said as a
    bug; now a request's 503 and a run's retryable refusal. ESTALE stays ours: Linux already
    retries the lookup once, so one that reaches us lasts (doubt review, 1b-3d-2)."""
    cc.reading_for.set(("u1", True))
    with pytest.raises(cc.ReaderBusy) as e:
        await cc.read_untrusted(b"a\n1\n", ".csv", _target=_no_descriptors)
    assert e.value.detail == "read descriptors" and "Try again" in e.value.user_message
    cc.reading_for.set(("u1", False))
    with pytest.raises(IngestionError) as e:
        await cc.read_untrusted(b"a\n1\n", ".csv", _target=_no_descriptors)
    assert e.value.retryable
    with pytest.raises(RuntimeError, match="Stale file handle"):
        await cc.read_untrusted(b"a\n1\n", ".csv", _target=_stale)


def _uploads(tmp_path, monkeypatch):
    root = tmp_path.resolve() / "uploads"
    (root / "u1").mkdir(parents=True)
    monkeypatch.setattr(cc, "_UPLOADS_DIR", root)
    return root


async def test_a_stored_path_outside_the_upload_root_is_never_read(tmp_path, monkeypatch):
    """1b-3c follow-up: chat's switch read a stored path no one had checked; `read_untrusted`
    checks every Path it is given. The refusal names no server path (doubt review)."""
    root = _uploads(tmp_path, monkeypatch)
    outside = tmp_path / "other.csv"
    outside.write_bytes(b"a\n1\n")
    monkeypatch.chdir(tmp_path)   # post-green audit: a relative path is checked too (P1)
    for path in (outside, root / "u1" / ".." / ".." / "other.csv", Path("other.csv")):
        with pytest.raises(ValueError, match="inside the uploads directory") as e:
            await cc.read_untrusted(path, ".csv")
        assert str(tmp_path) not in str(e.value)


async def test_a_folder_under_the_root_is_never_read_as_an_upload(tmp_path, monkeypatch):
    """Post-green audit (X2): `is_file`, not `exists`: a user's folder is no upload."""
    root = _uploads(tmp_path, monkeypatch)
    cc.reading_for.set(("u1", False))
    with pytest.raises(IngestionError) as e:
        await cc.read_untrusted(root / "u1", ".csv")
    assert e.value.detail == "missing upload"


async def test_a_symlink_loop_is_said_as_a_link_never_missing_or_a_crash(tmp_path, monkeypatch):
    """1b-3c follow-up: `is_file` swallows ELOOP (said "missing upload"), and on 3.11
    `resolve()` raises RuntimeError on a loop (a 500 in the owner check)."""
    root = _uploads(tmp_path, monkeypatch)
    loop = root / "u1" / "loop.csv"
    loop.symlink_to(loop)
    with pytest.raises(IngestionError) as e:
        await cc.read_untrusted(loop, ".csv")
    assert e.value.detail == "upload unreadable (a link)"
    assert cc.check_upload_owner(str(loop), "u1") == "the upload can't be opened (a link)"


async def test_a_gone_upload_root_is_our_error_said_once_never_a_missing_upload(tmp_path,
                                                                               monkeypatch, caplog):
    """1b-3c follow-up: a volume gone read as every upload "missing: upload it again"; it is the
    server's to fix: an error (a 500) naming the root, logged once by its caller (a run's _fail,
    chat's switch): its own ERROR line made two (review, 1b-3d-2)."""
    monkeypatch.setattr(cc, "_UPLOADS_DIR", tmp_path.resolve() / "gone")
    with caplog.at_level(logging.INFO, logger=cc.__name__), \
            pytest.raises(RuntimeError, match="upload root .*/gone is gone"):
        await cc.read_untrusted(tmp_path.resolve() / "gone" / "u1" / "x.csv", ".csv")
    assert caplog.records == []


async def test_a_missing_upload_is_a_warning_naming_it_under_the_root(tmp_path, monkeypatch,
                                                                     caplog):
    """Review 1b-3d-2: logged as its suffix at INFO, a volume mounted empty (every upload
    missing) was untraceable; its path under the root says whose and which, never the server's."""
    root = _uploads(tmp_path, monkeypatch)
    with caplog.at_level(logging.INFO, logger=cc.__name__), pytest.raises(IngestionError):
        await cc.read_untrusted(root / "u1" / "gone.csv", ".csv")
    assert [(r.levelno, r.getMessage()) for r in caplog.records] == [
        (logging.WARNING, "file read refused: stored upload missing (u1/gone.csv)")]


async def test_a_relative_stored_path_is_the_file_it_was_checked_as(tmp_path, monkeypatch):
    """Review 1b-3d-2: a relative path was checked against the API's directory and opened against
    the reader's (its forkserver's, started earlier): a chdir between made them two files."""
    root = _uploads(tmp_path, monkeypatch)
    (root / "u1" / "x.csv").write_bytes(b"a\n1\n")
    cc.start_reader()
    monkeypatch.chdir(tmp_path)
    cc.reading_for.set(("u1", False))
    df, _ = await cc.read_untrusted(Path("uploads/u1/x.csv"), ".csv")
    assert list(df["a"]) == [1]


def _table_full_in_pandas(content, suffix):   # a parser's own error over the host's full table
    try:
        raise OSError(errno.ENFILE, "Too many open files in system")
    except OSError as exc:
        raise ValueError("pandas could not open its temp file") from exc


class _NoDescriptor:
    def __reduce__(self):   # the result's write finds the host's file table full
        raise OSError(errno.ENFILE, "Too many open files in system")


def _table_full_at_write(content, suffix):
    return _NoDescriptor(), {}


@pytest.mark.parametrize("target", [_table_full_in_pandas, _table_full_at_write])
async def test_a_full_file_table_anywhere_in_the_read_is_try_again(target):
    """Review 1b-3d-2: only an ENFILE raised as itself was "try again"; one under a parser's
    error, or at the result's write, was our bug (a 500)."""
    cc.reading_for.set(("u1", False))
    with pytest.raises(IngestionError) as e:
        await cc.read_untrusted(b"a\n1\n", ".csv", _target=target)
    assert e.value.detail == "read descriptors" and e.value.retryable


def _chain(cause: BaseException, context: BaseException) -> ValueError:
    err = ValueError("a parser's error")
    err.__cause__, err.__context__ = cause, context
    return err


@pytest.mark.parametrize("exc", [
    OSError(errno.ENFILE, "table full"),
    _chain(OSError(errno.EIO, "io"), OSError(errno.ENFILE, "table full")),   # ENFILE walked first
], ids=["itself", "before_another_oserror"])
def test_a_full_file_table_is_said_as_try_again_wherever_the_chain_holds_it(exc):
    """1b-3d-2's record: `_said` runs in the reader child, whose forkserver mutmut started in its
    stats phase, so the child-side tests above never ran a mutant of it (7 survived). Called here,
    in the test's own process."""
    assert cc._said(exc) == ("retry", "read descriptors", cc._BUSY_SERVER)


def test_a_chain_with_no_full_file_table_is_never_try_again():
    assert cc._said(_chain(OSError(errno.EIO, "io"), OSError(errno.EMFILE, "own limit")))[0] != "retry"
    assert cc._said(OSError("no errno"))[0] == "bug"   # post-green audit (P7): errno None


async def test_a_csv_sources_test_names_no_server_path_and_says_a_loop(tmp_path, monkeypatch):
    """Review 1b-3d-2: "File not found: /app/uploads/..." told the user the server's layout, and
    a looped link escaped `test_connection` as a 500."""
    from orchestrator.state import ConnectorConfig, ConnectorType
    root = _uploads(tmp_path, monkeypatch)
    loop = root / "u1" / "loop.csv"
    loop.symlink_to(loop)
    said = [await cc.CSVConnector(ConnectorConfig(type=ConnectorType.CSV, file_path=str(p)))
            .test_connection() for p in (root / "u1" / "gone.csv", loop)]
    assert said == [(False, "File not found."), (False, cc._link_refused().user_message)]


def test_an_upload_a_delete_refuses_is_said(tmp_path, monkeypatch, caplog):
    """Review 1b-3d-2: a looped or foreign path left the file and no trace."""
    from memory.session_store import _delete_upload
    root = _uploads(tmp_path, monkeypatch)
    loop = root / "u1" / "loop.csv"
    loop.symlink_to(loop)
    with caplog.at_level(logging.WARNING, logger="memory.session_store"):
        _delete_upload(str(loop), "u1")
    assert "upload not deleted" in caplog.text and "a link" in caplog.text


def test_the_oom_probe_writes_back_the_score_it_read(tmp_path, monkeypatch):
    """Review 1b-3d-2, on any host: a probe opening read-only (every Linux host warned) or writing
    another value (1000: the API the OOM killer's first pick) passed the failure-only test."""
    import builtins
    real, adj = builtins.open, tmp_path / "oom_score_adj"
    adj.write_text("-17\n")
    monkeypatch.setattr(builtins, "open", lambda p, *a, **k: real(
        adj if str(p) == "/proc/self/oom_score_adj" else p, *a, **k))
    assert cc._oom_steerable() is True
    assert adj.read_text() == "-17\n"


@pytest.mark.skipif(sys.platform != "linux", reason="Linux's /proc")
def test_a_reader_that_can_steer_the_oom_killer_starts_silent_its_own_score_unchanged(caplog):
    """Review 1b-3d-2: only the probe's failure was tested: a probe writing another value (1000:
    the API the OOM killer's first pick) or opening read-only (every host warned) passed."""
    before = Path("/proc/self/oom_score_adj").read_text()
    with caplog.at_level(logging.WARNING, logger=cc.__name__):
        cc.start_reader()
    assert Path("/proc/self/oom_score_adj").read_text() == before
    assert "OOM killer" not in caplog.text


def test_a_reader_that_cant_steer_the_oom_killer_is_said_once_at_start(monkeypatch, caplog):
    """1b-3c follow-up: the child's `oom_score_adj` write failing on Linux passed in silence. The
    start probes it once, writing the process's own value back."""
    import builtins
    real = builtins.open

    def no_proc(path, *a, **k):
        if str(path) == "/proc/self/oom_score_adj":
            raise PermissionError(13, "Permission denied")
        return real(path, *a, **k)
    monkeypatch.setattr(builtins, "open", no_proc)
    monkeypatch.setattr(cc.sys, "platform", "linux")
    monkeypatch.setattr(cc, "_limits", lambda: (cc._READ_DATA, cc._READ_CPU))
    with caplog.at_level(logging.WARNING, logger=cc.__name__):
        cc.start_reader()
    assert caplog.text.count("OOM killer") == 1


def test_a_hosts_hard_file_size_limit_clamps_the_result_and_is_said_at_start(monkeypatch, caplog):
    """The child's FSIZE soft limit above a lower hard one failed setrlimit: no bound at all."""
    _hard(monkeypatch, "RLIMIT_FSIZE", 100 * 2**20)
    assert cc._result_cap() == 100 * 2**20 - 1
    monkeypatch.setattr(cc.sys, "platform", "linux")
    monkeypatch.setattr(cc, "_limits", lambda: (cc._READ_DATA, cc._READ_CPU))
    with caplog.at_level(logging.WARNING, logger=cc.__name__):
        cc.start_reader()
    assert "a 99 MB result" in caplog.text
