"""The reader's child (6c-fixes-1a-r2a, P58-39): every read of untrusted bytes runs in a forkserver
child whose memory and CPU the OS bounds, and anything the child can't finish is a refusal. The
mapping (`_outcome`) is tested here in process; the child itself with injected targets (an abort, a
segfault, a hang, our own bug), so a fixed pyarrow can't hide a broken path. The limits themselves
hold only on Linux (macOS enforces no RLIMIT_DATA or RLIMIT_CPU: measured on Darwin 25)."""
from __future__ import annotations

import asyncio
import builtins
import ctypes
import errno
import io
import os
import pickle
import signal
import sys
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


class _Unsayable(Exception):
    @property
    def __cause__(self):   # saying it runs out, as format_exception did near the limit (CI)
        raise MemoryError


def _unsayable(content, suffix):
    raise _Unsayable


def _refuse(content, suffix):
    raise IngestionError("too many cells", "The file has too many cells.")


def _wide(content, suffix):
    return pd.DataFrame({"a": ["x" * 1000] * 5000, "b": range(5000)}), {"format": "csv"}


def _allocate(content, suffix):
    return bytearray(4 * GIB), {}


def _spin(content, suffix):
    while True:
        pass


def _pandas_hides_memory(content, suffix):
    """pandas' `_parse_sheet`: `err.args[0]` on an arg-less MemoryError raises IndexError, which
    the xlsx reader says as a damaged file (R9 on Linux, r2b)."""
    try:
        try:
            raise MemoryError
        except Exception as err:
            err.args[0]   # noqa: B018 — pandas' own line, as it raises
    except IndexError as exc:
        raise cc._not_a_table(exc, "excel") from exc


def _hides_memory_as_a_bug(content, suffix):
    try:
        raise MemoryError
    except MemoryError:
        raise RuntimeError("a parser's own error while it handled one") from None


def _hides_memory_under_a_cause(content, suffix):
    """`raise X from Y` while handling a MemoryError: the memory is the context, Y the cause
    (r2b review: a walk of `__cause__ or __context__` took Y and never saw it)."""
    try:
        raise MemoryError
    except MemoryError:
        raise RuntimeError("a parser's own error") from ValueError("its cause")


def _own_context(content, suffix):
    exc = ValueError("its own context")
    exc.__context__ = exc
    raise IngestionError("json", "not records") from exc


def _two_step_cycle(content, suffix):
    a, b = ValueError("a"), KeyError("b")
    a.__context__, b.__cause__ = b, a
    raise IngestionError("json", "not records") from a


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
    assert "more memory to read than a file read may use (2.5 GB)" in _words(e.value)


def test_a_refusal_well_under_the_limit_keeps_its_own_words():
    with pytest.raises(IngestionError) as e:
        cc._outcome(0, ("refused", "excel: XMLSyntaxError", "Not a table.", int(0.5 * 2.5 * GIB),
                        1.0), False, LIMITS)
    assert e.value.user_message == "Not a table."


def test_running_out_of_cpu_says_so_in_its_own_words():
    with pytest.raises(IngestionError) as e:
        cc._outcome(-signal.SIGXCPU, None, False, LIMITS)
    assert e.value.detail == "read time"
    assert "more than 30 seconds of computing" in _words(e.value)


def test_our_wall_clock_kill_says_the_wall_clock_never_the_cpu_limit():
    """r2a review: a child killed at 120 s of wall time was told as "30 seconds"."""
    with pytest.raises(IngestionError) as e:
        cc._outcome(-signal.SIGKILL, None, True, LIMITS)
    assert e.value.detail == "read wall time"
    assert "longer than 2 minutes" in _words(e.value)


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT, signal.SIGHUP])
def test_a_stop_sent_to_the_service_is_never_the_files_fault(sig):
    """r2a review: a deploy's SIGTERM read as "can't be read as a table"; Ctrl-C as our bug."""
    with pytest.raises(IngestionError) as e:
        cc._outcome(-sig, None, False, LIMITS)
    assert e.value.detail == "read interrupted" and e.value.retryable
    assert "Try again" in _words(e.value)


def test_a_result_past_its_cap_says_so_in_its_detail():
    with pytest.raises(IngestionError) as e:
        cc._outcome(0, ("too large", 600 * 2**20, None, None, None), False, LIMITS)
    assert e.value.detail == "read result too large"
    assert "more than 512 MB of data" in _words(e.value)   # the cap's words, not memory's (1b-2)


def test_the_words_say_the_limit_in_force():
    """r2a review: a host's lower hard limit was used while the words still said 2.5 GB."""
    with pytest.raises(IngestionError) as e:
        cc._outcome(0, ("memory", None, None, 1, 0.1), False, (GIB, 20))
    assert "(1 GB)" in _words(e.value)


def test_the_limits_are_clamped_to_the_hard_limits_this_process_inherited(monkeypatch):
    import resource
    real = resource.getrlimit
    monkeypatch.setattr(resource, "getrlimit", lambda r: (GIB, GIB) if r == resource.RLIMIT_DATA
                        else real(r))
    assert cc._limits()[0] == GIB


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

async def test_a_file_reads_through_the_child():
    df, info = await cc.read_untrusted(b"a,b\n1,2\n3,4\n", ".csv")
    assert df.to_dict("list") == {"a": [1, 3], "b": [2, 4]} and info["format"] == "csv"


async def test_the_childs_refusal_reaches_the_caller():
    with pytest.raises(IngestionError) as e:
        await cc.read_untrusted(b"x", ".csv", _target=_refuse)
    assert e.value.user_message == "The file has too many cells."


@pytest.mark.parametrize("target", [_abort, _segfault])
async def test_a_crashing_parser_is_refused_and_the_caller_lives_without_a_core_file(target):
    before = set(Path.cwd().glob("core*"))
    with pytest.raises(IngestionError):
        await cc.read_untrusted(b"x", ".parquet", _target=target)
    assert set(Path.cwd().glob("core*")) == before


def _core_limit(content, suffix):   # the child's own core limit, as a one-cell frame
    import resource
    return pd.DataFrame({"core": [resource.getrlimit(resource.RLIMIT_CORE)[0]]}), {}


async def test_a_crash_can_dump_no_core_whatever_the_hosts_core_pattern():
    """The no-core-file test sees a core only where the host writes one to the work dir (test
    review): the child's own limit is read here."""
    df, _ = await cc.read_untrusted(b"x", ".csv", _target=_core_limit)
    assert df["core"].iloc[0] == 0


def _oom_adj(content, suffix):   # the child's own OOM-killer adjustment, as a one-cell frame
    return pd.DataFrame({"adj": [int(Path("/proc/self/oom_score_adj").read_text())]}), {}


@pytest.mark.skipif(sys.platform != "linux", reason="/proc/self/oom_score_adj is Linux's")
async def test_the_reader_child_is_the_oom_killers_first_pick():
    """1b-3b-2-3b: at its RLIMIT_DATA the child leaves ~74 MiB of the api's limit; in a cgroup OOM
    the kernel could pick the API, holding every waiting request. The child raises its own (an
    unprivileged process may), so it goes first."""
    df, _ = await asyncio.wait_for(cc.read_untrusted(b"x", ".csv", _target=_oom_adj), 30)
    assert df["adj"].iloc[0] == 1000


async def test_pyarrows_own_abort_on_a_crafted_parquet_is_refused():
    """R5: a byte-flipped parquet (fuzz seed 2) ended the API process in pyarrow's C++
    (`Definition level histogram size mismatch`, exit 134)."""
    content = (Path(__file__).parent / "fixtures" / "parquet_abort.parquet").read_bytes()
    with pytest.raises(IngestionError):
        await cc.read_untrusted(content, ".parquet")


async def test_a_read_past_the_wall_clock_is_killed(monkeypatch):
    monkeypatch.setattr(cc, "_READ_WALL", 1)
    t = time.monotonic()
    with pytest.raises(IngestionError) as e:
        await cc.read_untrusted(b"x", ".csv", _target=_hang)
    assert e.value.detail == "read wall time" and time.monotonic() - t < 30


async def test_our_bug_in_the_child_is_raised_as_a_bug():
    with pytest.raises(RuntimeError, match="a bug of ours"):
        await cc.read_untrusted(b"x", ".csv", _target=_our_bug)


async def test_an_error_the_child_runs_out_of_memory_saying_is_said_as_memory():
    """CI, 1b-1 (r2b's minor, then a red shard): near the limit `_said`'s format_exception ran
    out itself, so the child died in its handler and the parent said "ended without a result"."""
    with pytest.raises(IngestionError) as e:
        await cc.read_untrusted(b"x", ".csv", _target=_unsayable)
    assert "more memory" in e.value.user_message


async def test_a_result_past_its_cap_is_refused_before_it_is_unpickled(monkeypatch):
    monkeypatch.setattr(cc, "_MAX_RESULT", 2**20)
    with pytest.raises(IngestionError) as e:
        await cc.read_untrusted(b"x", ".csv", _target=_wide)
    assert e.value.detail == "read result too large"


def _slow(content, suffix):
    time.sleep(1)
    return pd.DataFrame({"a": [1]}), {}


async def test_reads_queue_one_at_a_time_and_none_is_refused_as_busy():
    """r2a review: a read waiting more than 30 s was refused "busy" (4 worker runs at once failed
    ordinary reads), and its wait held a thread of the API's executor."""
    t = time.monotonic()
    got = await asyncio.gather(*(cc.read_untrusted(b"x", ".csv", _target=_slow) for _ in range(3)))
    assert [len(df) for df, _ in got] == [1, 1, 1] and time.monotonic() - t >= 3   # one at a time


async def test_a_queued_read_holds_no_executor_thread(monkeypatch):
    """The queue is in asyncio: a read waiting its turn leaves the default executor free."""
    from concurrent.futures import ThreadPoolExecutor
    asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(max_workers=2))
    reads = [asyncio.ensure_future(cc.read_untrusted(b"x", ".csv", _target=_slow))
             for _ in range(4)]
    await asyncio.sleep(0.3)
    t = time.monotonic()
    await asyncio.to_thread(lambda: None)   # one reading, three queued: a thread is free
    assert time.monotonic() - t < 0.5
    await asyncio.gather(*reads)


async def test_a_caller_that_leaves_kills_its_child_and_frees_the_reader():
    """r2a review 2: timed from the cancel itself, not only the next read's own time."""
    reading = asyncio.ensure_future(cc.read_untrusted(b"x", ".csv", _target=_hang))
    await asyncio.sleep(1)
    t = time.monotonic()
    reading.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(asyncio.shield(reading), 10)
    await cc.read_untrusted(b"a\n1\n", ".csv")   # the reader is free at once, never at 120 s
    assert time.monotonic() - t < 10


class _SlowStart:
    """A child whose start takes 0.5 s: a cancel lands while it is starting, before it is on the
    caller's list (r2a review 2: that child was left to run 120 s)."""
    made: list = []

    def __init__(self, *args, **kwargs):
        self._p = _REAL_CTX.Process(*args, **kwargs)
        _SlowStart.made.append(self._p)

    def start(self):
        time.sleep(0.5)
        self._p.start()

    def __getattr__(self, name):
        return getattr(self._p, name)


_REAL_CTX = cc._CTX


@pytest.mark.parametrize("cancels", [1, 2])
async def test_a_caller_that_leaves_while_its_child_starts_kills_it(monkeypatch, cancels):
    """Once: the child started after the cancel is killed, not left 120 s. Twice: a second cancel
    never frees the reader before the first one's child is dead."""
    monkeypatch.setattr(cc, "_CTX", type("Ctx", (), {"Process": _SlowStart}))
    _SlowStart.made.clear()
    reading = asyncio.ensure_future(cc.read_untrusted(b"x", ".csv", _target=_hang))
    await asyncio.sleep(0.1)
    t = time.monotonic()
    for _ in range(cancels):
        reading.cancel()
        await asyncio.sleep(0.1)
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(asyncio.shield(reading), 10)
    [child] = _SlowStart.made
    assert child.exitcode is not None and time.monotonic() - t < 10   # dead when the caller left


async def test_a_bug_that_ends_a_read_its_caller_left_is_still_logged(monkeypatch, caplog):
    """r2a re-review (silent-failure hunt): review 2's cancel path retrieved the read's exception
    only to quiet asyncio, so our own bug, raised as the caller left, vanished without a line."""
    import threading
    entered = threading.Event()

    def buggy(*a, **k):
        entered.set()
        time.sleep(0.3)   # the caller cancels here, past both of the thread's `left` checks
        raise RuntimeError("file reader: a bug in the reader")
    monkeypatch.setattr(cc, "_outcome", buggy)
    reading = asyncio.ensure_future(cc.read_untrusted(b"a\n1\n", ".csv"))
    assert await asyncio.to_thread(entered.wait, 30)
    reading.cancel()
    with pytest.raises(asyncio.CancelledError):
        await reading
    assert "a bug in the reader" in caplog.text and "after its caller left" in caplog.text


def _big_result(content, suffix):
    return b"x" * (8 * 2**20), {}


@pytest.mark.parametrize("shape", [False, True])   # 1b-3c: a shape read dumps the frame first
async def test_a_result_past_its_cap_is_never_written_whole(monkeypatch, shape):
    """r2a review 2: the child wrote its whole result (1.1 GB measured) to the temp directory
    before the parent saw its size; the OS bounds what it writes at the cap."""
    monkeypatch.setattr(cc, "_MAX_RESULT", 2**20)
    sizes, unlink = [], os.unlink

    def measured(path):
        sizes.append(os.path.getsize(path))
        unlink(path)
    monkeypatch.setattr(cc.os, "unlink", measured)
    with pytest.raises(IngestionError) as e:
        await asyncio.wait_for(cc.read_untrusted(b"x", ".csv", _target=_big_result, shape=shape),
                               60)
    assert e.value.detail == "read result too large" and sizes and max(sizes) <= 2**20 + 1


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
async def test_memory_past_the_limit_is_refused_in_memory_words():
    with pytest.raises(IngestionError) as e:
        await cc.read_untrusted(b"x", ".csv", _target=_allocate)
    assert e.value.detail == "read memory"


@pytest.mark.parametrize("target", [_pandas_hides_memory, _hides_memory_as_a_bug,
                                    _hides_memory_under_a_cause])
async def test_memory_a_parser_hid_behind_its_own_error_is_said_as_memory(target):
    """P58-39 recurrence (r2b, R9): r2a's memory words were judged by the top exception's type
    and the resident peak; a MemoryError in the chain under a parser's IndexError was told "not
    a table", and one under a RuntimeError would be our bug. The chain decides."""
    with pytest.raises(IngestionError) as e:
        await cc.read_untrusted(b"x", ".csv", _target=target)
    assert e.value.detail == "read memory"


def _raised(target) -> BaseException:
    try:
        target(b"x", ".csv")
    except BaseException as exc:   # noqa: BLE001
        return exc
    raise AssertionError("raised nothing")


def test_how_the_child_says_an_end_in_process():
    """`_said`, in process (mutmut can't see into the child): memory anywhere in the chain, then
    our refusal, then our bug; a cycle ends."""
    assert cc._said(_raised(_pandas_hides_memory)) == ("memory", None, None)
    assert cc._said(_raised(_hides_memory_as_a_bug)) == ("memory", None, None)
    assert cc._said(_raised(_hides_memory_under_a_cause)) == ("memory", None, None)
    assert cc._said(MemoryError()) == ("memory", None, None)
    assert cc._said(_raised(_own_context)) == ("refused", "json", "not records")
    assert cc._said(_raised(_two_step_cycle)) == ("refused", "json", "not records")
    # the walk keeps every pending link (mutation record r2b: `break` on a missing link, and a
    # stack replaced instead of extended, both survived): memory behind a missing context, and
    # memory behind the cause while the context branch is walked first
    behind_none = RuntimeError("from")
    behind_none.__cause__ = MemoryError()   # no context: a None is popped first
    assert cc._said(behind_none) == ("memory", None, None)
    cause, other = ValueError("cause"), KeyError("context")
    cause.__context__, other.__context__ = MemoryError(), ValueError("deeper")
    both = RuntimeError("both")
    both.__cause__, both.__context__ = cause, other
    assert cc._said(both) == ("memory", None, None)
    # an exception group (1b-3c, r2b minor): its members are walked, nested groups and a group in
    # the chain too; a group holding no MemoryError is still our bug
    assert cc._said(ExceptionGroup("g", [ValueError("v"), MemoryError()])) == ("memory", None, None)
    nested = ExceptionGroup("outer", [KeyError("k"), ExceptionGroup("inner", [MemoryError()])])
    assert cc._said(nested) == ("memory", None, None)
    in_chain = RuntimeError("top")
    in_chain.__context__ = ExceptionGroup("g", [MemoryError()])
    assert cc._said(in_chain) == ("memory", None, None)
    assert cc._said(ExceptionGroup("g", [ValueError("v")]))[0] == "bug"
    kind, trace, extra = cc._said(_raised(_our_bug))
    assert (kind, extra) == ("bug", None) and "KeyError: 'a bug of ours'" in trace
    lines = trace.splitlines()   # Python's own traceback, line for line, as the log shows it
    assert lines[0] == "Traceback (most recent call last):" and lines[1].startswith("  File ")


async def test_an_exception_that_is_its_own_context_is_said_by_its_own_type():
    with pytest.raises(IngestionError) as e:
        await cc.read_untrusted(b"x", ".csv", _target=_own_context)
    assert e.value.detail == "json"


@LINUX
async def test_cpu_past_the_limit_is_refused_in_time_words(monkeypatch):
    monkeypatch.setattr(cc, "_READ_CPU", 1)
    with pytest.raises(IngestionError) as e:
        await cc.read_untrusted(b"x", ".csv", _target=_spin)
    assert e.value.detail == "read time"


_UNDER_A_LOWER_HARD_LIMIT = """
import asyncio, resource, sys
resource.setrlimit(resource.RLIMIT_DATA, (2**30, 2**30))   # the host's hard limit, below ours
from connectors import csv_connector as cc
from tests.test_read_child import _allocate, _spin
for target in (_allocate, _spin):
    if target is _spin:   # the memory case at the product's CPU limit, never a lowered one (P58-77)
        cc._READ_CPU = 1
    try:
        asyncio.run(cc.read_untrusted(b"x", ".csv", _target=target))
    except cc.IngestionError as e:
        print(e.detail, "|", e.user_message)
"""


@LINUX
@pytest.mark.xdist_group("at_cap")
def test_a_hosts_lower_hard_limit_still_bounds_both_and_the_words_say_it():
    """r2a review: one setrlimit past the inherited hard limit failed, and the CPU limit in the
    same try was never set (a child ran unbounded); the words still said 2.5 GB."""
    import subprocess
    out = subprocess.run([sys.executable, "-c", _UNDER_A_LOWER_HARD_LIMIT], capture_output=True,
                         text=True, timeout=200, cwd=Path(__file__).parent.parent).stdout
    assert "read memory | " in out and "(1 GB)" in out
    assert "read time | " in out   # the CPU limit set although the data limit was clamped


# ── a stored upload is opened in the child; a shape read hands back (columns, rows) (1b-3c) ──────

async def test_a_stored_upload_is_read_by_its_path_in_the_child_never_in_the_api(tmp_path,
                                                                                 monkeypatch):
    """A run's or a switch's read held the file's bytes in the API while it waited (up to the
    100 MB cap), then pickled them to the child: the child opens the path itself."""
    monkeypatch.setattr(cc, "_UPLOADS_DIR", tmp_path.resolve())   # 1b-3d-2: every Path is checked
    path = tmp_path / "x.csv"
    path.write_bytes(b"a,b\n1,2\n3,4\n")
    opened = []
    # os.open, io.open (Path.read_bytes) and builtins.open (`open()`: patching io.open doesn't
    # rebind it; pre-merge audit, an `open(p).read()` in the parent passed)
    for mod, name in [(os, "open"), (io, "open"), (builtins, "open")]:
        real = getattr(mod, name)
        monkeypatch.setattr(mod, name, lambda p, *a, real=real, **k: opened.append(p) or
                            real(p, *a, **k))
    df, _ = await asyncio.wait_for(cc.read_untrusted(path, ".csv"), 30)
    assert list(df.columns) == ["a", "b"] and len(df) == 2
    assert opened and str(path) not in map(str, opened)   # never opened here: the child did


def test_a_stored_upload_the_child_cant_open_is_refused_in_words(tmp_path, monkeypatch):
    """In process (mutmut can't see into the child): a missing upload and a planted symlink are
    refusals in words; the server's own fault (out of descriptors, a volume with the wrong owner,
    an I/O error) stays our bug, with its traceback and errno (silent-failure review: said as
    "upload again", an operator never heard of it)."""
    with pytest.raises(IngestionError) as e:
        cc._bytes_of(tmp_path / "gone.csv")
    assert (e.value.detail, e.value.user_message) == ("missing upload", "The file behind this "
                                                      "dataset is no longer available. Upload it "
                                                      "again to continue.")
    (tmp_path / "x.csv").write_bytes(b"a\n1\n")
    assert cc._bytes_of(tmp_path / "x.csv") == b"a\n1\n" and cc._bytes_of(b"raw") == b"raw"
    (tmp_path / "link.csv").symlink_to(tmp_path / "x.csv")
    with pytest.raises(IngestionError) as e:   # O_NOFOLLOW: ELOOP
        cc._bytes_of(tmp_path / "link.csv")
    assert (e.value.detail, e.value.user_message) == ("upload unreadable (a link)", "The file "
                                                      "behind this dataset can't be opened. "
                                                      "Upload it again to continue.")
    for err in [PermissionError(errno.EACCES, "Permission denied"),
                OSError(errno.EIO, "Input/output error"), OSError(errno.EMFILE, "Too many")]:
        def fail(*a, err=err, **k):
            raise err
        monkeypatch.setattr(cc.os, "open", fail)
        with pytest.raises(OSError, match=err.strerror) as e:
            cc._bytes_of(tmp_path / "x.csv")
        assert e.value is err
        monkeypatch.undo()


def _through_the_run(path):   # a run's read: the ingestion connector (review 1b-3d-2: it
    from orchestrator.state import ConnectorConfig, ConnectorType   # resolved the path, untested)
    return cc.CSVConnector(ConnectorConfig(type=ConnectorType.CSV, file_path=str(path)))._read()


@pytest.mark.parametrize("read", [lambda p: cc.read_untrusted(p, ".csv"), _through_the_run],
                         ids=["read_untrusted", "a run"])
async def test_a_link_reaches_the_child_and_is_refused_there_in_words(tmp_path, monkeypatch, read):
    """Pre-merge audit: every missing case stopped at the parent's `is_file`, so no test saw the
    child's own `_bytes_of` (it must stay inside the child's `try`, or a link is "our bug"). A
    symlink passes `is_file` (it follows) and is refused by the child's O_NOFOLLOW. (A relative
    path: test_read_minors' chdir test.) 1b-3d-2: the parent's check resolves the link (inside the root, so it passes) and hands the
    child the path unresolved: the child's refusal is this test's guard."""
    monkeypatch.setattr(cc, "_UPLOADS_DIR", tmp_path.resolve())
    (tmp_path / "x.csv").write_bytes(b"a\n1\n")
    (tmp_path / "link.csv").symlink_to(tmp_path / "x.csv")
    with pytest.raises(IngestionError) as e:
        await asyncio.wait_for(read(tmp_path / "link.csv"), 30)
    assert e.value.detail == "upload unreadable (a link)"


def _frame_bytes(suffix: str) -> bytes:
    df = pd.DataFrame({"a": [1, 2, 3], "b": ["x", "y", "z"]})
    buf = io.BytesIO()
    if suffix == ".xlsx":
        df.to_excel(buf, index=False)
    elif suffix == ".parquet":
        df.to_parquet(buf, index=False)
    elif suffix == ".json":
        buf.write(df.to_json(orient="records").encode())
    else:
        buf.write(df.to_csv(index=False).encode())
    return buf.getvalue()


@pytest.mark.parametrize("suffix", [".csv", ".xlsx", ".json", ".parquet"])
async def test_a_shape_read_hands_back_the_columns_and_rows_never_the_frame(suffix):
    """The upload's check unpickled the whole frame into the API (up to the 512 MiB result cap)
    for its columns and row count: the child sends those two only."""
    content = _frame_bytes(suffix)
    shape, _ = await asyncio.wait_for(cc.read_untrusted(content, suffix, shape=True), 30)
    df, _ = await asyncio.wait_for(cc.read_untrusted(content, suffix), 30)
    assert isinstance(shape, tuple) and shape == (list(df.columns), len(df))


@pytest.mark.parametrize(("content", "suffix"), [(b"not a parquet file", ".parquet"),
                                                 (b"PK\x03\x04 not a workbook", ".xlsx")])
async def test_a_file_the_reader_refuses_is_refused_in_the_same_words_by_a_shape_read(
        content, suffix):
    """1b-3c post-green holdout (MISSED): a shape read rewrote the child's file for any outcome,
    not only a frame, so an upload the reader refuses (every bad upload goes through `_shape`)
    lost its reason. The upload's refusal must be the run's."""
    with pytest.raises(IngestionError) as whole:
        await asyncio.wait_for(cc.read_untrusted(content, suffix), 30)
    with pytest.raises(IngestionError) as shape:
        await asyncio.wait_for(cc.read_untrusted(content, suffix, shape=True), 30)
    assert (shape.value.detail, shape.value.user_message) == (
        whole.value.detail, whole.value.user_message)
    assert not whole.value.detail.startswith("read ")   # a refusal of the file, not a bound


def test_a_shape_is_written_only_for_a_frame_whose_dump_fit_the_cap():
    """In process: the child dumps the frame as a run's read does first (a file the upload passes
    is one every run can read, r2a), then writes its shape; a dump past the cap stays too large
    where no RLIMIT_FSIZE stopped it (macOS)."""
    out = ("ok", pd.DataFrame({"a": [1, 2], "b": [3, 4]}), {"x": 1})
    assert cc._shape_of(out, 100, 100) == ("ok", (["a", "b"], 2), {"x": 1})
    assert cc._shape_of(out, 101, 100) == ("too large", None, None)


async def test_the_upload_check_asks_the_child_for_the_shape_only(monkeypatch):
    from api.routes import connectors as routes
    asked = {}

    async def spy(content, suffix, **kw):
        asked.update(kw)
        return (["a"], 1), {}
    monkeypatch.setattr(routes, "read_untrusted", spy)
    assert await routes._shape(b"a\n1\n", ".csv") == (["a"], 1) and asked.get("shape") is True


def test_a_test_that_lowers_the_cpu_limit_expects_only_time_words():
    """P58-77 recurrence: memory tests lowered the child's CPU limit to 5 s on a 3 s measurement
    (a fast machine's Linux VM); CI's slower runner spent the 5 s first and said time. A lowered CPU
    limit only belongs in a test of the time words; a memory test runs at the product's limit.
    Reads `monkeypatch.setattr(…, "_READ_CPU", n)` in every test file (a child script's own
    assignment is the script's test to keep in order: test_a_hosts_lower_hard_limit…)."""
    import ast
    bad = []
    for path in sorted(Path(__file__).parent.glob("test_*.py")):
        tree = ast.parse(path.read_text())
        for fn in ast.walk(tree):
            if not (isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and fn.name.startswith("test_")):
                continue
            nodes = list(ast.walk(fn))   # the decorators too: a parametrize list's words
            lowered = any(isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute)
                          and c.func.attr == "setattr" and len(c.args) == 3
                          and isinstance(c.args[1], ast.Constant) and c.args[1].value == "_READ_CPU"
                          and isinstance(c.args[2], ast.Constant)
                          and isinstance(c.args[2].value, int) and c.args[2].value < cc._READ_CPU
                          for c in nodes)
            if lowered and any(isinstance(n, ast.Constant) and isinstance(n.value, str)
                               and "read memory" in n.value for n in nodes):
                bad.append(f"{path.name}::{fn.name}")
    assert not bad, f"a lowered CPU limit in a test that expects memory words: {bad}"


def _child_only(source: str) -> dict[str, set[str]]:
    """Each top-level function called by name, transitively, from a `@_runs_in_child` one and
    never by name from any other code of the module: {name: the functions it is reached from}.
    A function passed as a value (`(target or _read_bytes)(...)`) is not followed: the parser is
    tested in the test process, and mutmut mutates it there."""
    import ast
    tree = ast.parse(source)
    defs = {n.name: n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}

    def calls(node):
        return {c.func.id for c in ast.walk(node) if isinstance(c, ast.Call)
                and isinstance(c.func, ast.Name) and c.func.id in defs}
    deco = {k for k, n in defs.items() if any("_runs_in_child" in (getattr(d, "id", None),
                                                                  getattr(d, "attr", None))
                                              for d in n.decorator_list)}
    reached: dict[str, set[str]] = {}
    todo = list(deco)
    while todo:
        at = todo.pop()
        for c in calls(defs[at]) - deco:
            if c not in reached:
                todo.append(c)
            reached.setdefault(c, set()).add(at)
    parent = set().union(*(calls(n) for k, n in defs.items() if k not in deco and k not in reached),
                         *(calls(n) for n in tree.body
                           if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))))
    return {k: v for k, v in reached.items() if k not in parent}


def test_child_only_code_is_decorated_or_called_in_the_test_process():
    """Retro 1b-3d-2 (P58-126 recurrence, filed as P58-137): mutmut picks a mutant by an
    environment variable the forkserver child never gets, so code only the child runs is never
    mutated there. `@_runs_in_child` was hand-placed on `_child` only, and `_said` (child-only,
    undecorated) had 7 false survivors and cost a second record. Each child-only function is
    decorated (mutmut skips it; evidence asks a plant) or some test calls it by name in its own
    process (mutmut measures it there, as `_said` scored 10/10)."""
    import ast
    import warnings
    only = _child_only(Path(cc.__file__).read_text())
    assert {"_said", "_shape_of", "_bytes_of"} <= set(only), only   # the walk finds today's
    # a real call only (`cc._said(...)` or `_said(...)`), never a comment or a string (review);
    # parsing every test file says other files' `'\$'` escapes: not this test's news
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        warnings.simplefilter("ignore", DeprecationWarning)
        called = {getattr(c.func, "attr", None) or getattr(c.func, "id", None)
                  for p in Path(__file__).parent.glob("test_*.py")
                  for c in ast.walk(ast.parse(p.read_text())) if isinstance(c, ast.Call)}
    bare = sorted(k for k in only if k not in called)
    assert bare == [], (f"child-only, never called in a test's process: {bare}; call each from a "
                        "test, or decorate it @_runs_in_child and delete its gate.json key")


def test_the_child_walk_follows_calls_only_and_drops_what_the_parent_calls():
    src = ("def _runs_in_child(f):\n    return f\n\n\n@_runs_in_child\ndef _child():\n"
           "    (target or _parse)()\n    _a()\n    _both()\n    _e()\n\n    def inner():\n"
           "        _f()\n\n\ndef _a():\n    _b()\n    _c()\n\n\n"
           "def _b():\n    pass\n\n\nasync def _c():\n    await _d()\n\n\nasync def _d():\n"
           "    pass\n\n\n@_runs_in_child\ndef _e():\n    _a()\n\n\ndef _f():\n    pass\n\n\n"
           "def _both():\n    pass\n\n\ndef _parse():\n    pass\n\n\ndef read():\n    _both()\n")
    # async defs are followed; a decorated callee is no child-only helper (it is decorated);
    # a call in a nested def counts as the outer function's (review: the edges were untested)
    assert _child_only(src) == {"_a": {"_child", "_e"}, "_b": {"_a"}, "_c": {"_a"},
                                "_d": {"_c"}, "_f": {"_child"}}
