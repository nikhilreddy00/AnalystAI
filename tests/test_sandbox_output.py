"""The sandbox's output is bounded at the stream (P58-86 (a), 6c-fixes-1b-1): one byte budget over
every channel e2b streams back (stdout, stderr, results, errors), counted in the callbacks e2b
calls per message, so a flood stops the stream instead of being held whole in the API. The fake
sandbox below drives e2b's own `async_parse_output` with stream lines as the Jupyter server sends
them (e2b-code-interpreter 2.11: append, then the callback; a raise in it ends the read)."""
from __future__ import annotations

import asyncio
import contextlib
import io
import json

import numpy as np
import pandas as pd
import pytest
from e2b_code_interpreter.models import Execution, async_parse_output

import sandbox.executor as ex


def _line(kind: str, **data) -> str:
    return json.dumps({"type": kind, **data})


def _stdout(text: str) -> str:
    return _line("stdout", text=text, timestamp=0)


class _Sandbox:
    """Streams its lines through e2b's parser with the callbacks run_code passes."""

    def __init__(self, lines: list[str]):
        self.lines, self.read, self.killed = lines, 0, False

    async def run_code(self, code, timeout=None, on_stdout=None, on_stderr=None, on_result=None,
                       on_error=None, **_):
        execution = Execution()
        for line in self.lines:
            self.read += 1
            await async_parse_output(execution, line, on_stdout=on_stdout, on_stderr=on_stderr,
                                     on_result=on_result, on_error=on_error)
        return execution

    async def kill(self):
        self.killed = True


def _run(monkeypatch, lines: list[str], budget: int | None = None) -> tuple[ex.ExecutionResult,
                                                                              _Sandbox]:
    box = _Sandbox(lines)

    async def create(**_):
        return box
    monkeypatch.setenv("E2B_API_KEY", "test")
    monkeypatch.setattr(ex.AsyncSandbox, "create", create)
    if budget is not None:
        monkeypatch.setattr(ex, "OUTPUT_BUDGET", budget)
    return asyncio.run(ex.run_code("print(1)")), box


def _widest_result() -> str:
    """The widest result a model's code writes for a frame the reader admits, measured (1b-1):
    `df.describe().to_dict()` over 10,000 columns whose names reach their 2 Mi-character total in
    emoji (JSON escapes each as 12 bytes): 25.5 MiB. The widest ordinary frame's: 2.2 MiB."""
    names = [f"{i:05d}".ljust(209, "\U0001F600") for i in range(10_000)]
    df = pd.DataFrame(np.random.default_rng(0).random((20, 10_000)), columns=names)
    return json.dumps({"eda_summary": df.describe().to_dict()}, default=str)


def test_the_widest_result_the_reader_admits_passes_under_the_budget(monkeypatch):
    """Must-pass, measured before the budget: the budget is 2x it, rounded up to a power of 2."""
    out = _widest_result()
    assert 25 * 2**20 < len(out) < ex.OUTPUT_BUDGET / 2
    result, box = _run(monkeypatch, [_stdout(out[i:i + 2**20]) for i in range(0, len(out), 2**20)]
                       + [_stdout("\n")])
    assert result.error is None and json.loads(result.output_json) == json.loads(out)


@pytest.mark.parametrize("channel", ["stdout", "stderr", "result", "error"])
def test_output_past_the_budget_on_any_channel_stops_the_stream_in_words(monkeypatch, channel):
    """Ordinary but too big: a model's code that prints the whole frame in chunks, a warning per
    row on stderr, a chart per group, a huge exception message. Each stops at the budget: the
    stream isn't read further and the sandbox is still killed."""
    chunk = "x" * 1000
    lines = {"stdout": [_stdout(chunk)] * 50,
             "stderr": [_line("stderr", text=chunk, timestamp=0)] * 50,
             "result": [_line("result", png=chunk, is_main_result=False)] * 50,
             "error": [_line("error", name="ValueError", value=chunk * 50, traceback="")],
             }[channel]
    result, box = _run(monkeypatch, lines, budget=10_000)
    assert result.error_name == "SandboxOutputTooLarge" and result.output_json is None
    assert box.read <= 11 and box.killed
    assert result.stdout == "" and "10,000 bytes" in result.error


def test_many_small_messages_count_as_one_total(monkeypatch):
    """The budget is a total, not a cap on one message: 11 messages of 1,000 bytes past 10,000."""
    result, _ = _run(monkeypatch, [_stdout("y" * 1000)] * 11, budget=10_000)
    assert result.error_name == "SandboxOutputTooLarge"
    result, _ = _run(monkeypatch, [_stdout("y" * 1000)] * 10, budget=10_000)
    assert result.error is None


def _kernel(code: str, budget: int) -> str:
    """Runs the in-kernel guard then `code` here, as the sandbox's kernel would."""
    from agents.analysis_agent import stdout_guard
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        g: dict = {}
        exec(stdout_guard(budget) + "\n" + code, g)
    return out.getvalue()


def test_the_kernel_refuses_one_print_past_the_budget_and_stays_refused():
    """Defence in depth: an ordinary `print(df.to_string())` never leaves the kernel (one message
    is built whole in the API before e2b's callback sees it). Sticky: the model's code swallowing
    the first refusal doesn't let the result through after it."""
    assert _kernel("print('a' * 50)", 100) == "a" * 50 + "\n"
    with pytest.raises(Exception, match="output past 100 bytes") as e:
        _kernel("print('a' * 200)", 100)
    assert type(e.value).__name__ == "SandboxOutputTooLarge"
    with pytest.raises(Exception, match="output past 100 bytes") as e:
        _kernel("try:\n    print('a' * 200)\nexcept Exception:\n    pass\nprint('{}')", 100)
    assert type(e.value).__name__ == "SandboxOutputTooLarge"


def test_stderr_shares_the_kernel_budget():
    """Review 1b-1: a warning per row goes to stderr, which the guard didn't wrap (written
    directly: pytest captures `warnings.warn` itself)."""
    with pytest.raises(Exception, match="output past 100 bytes") as e:
        _kernel("import sys\nprint('a' * 60)\nsys.stderr.write('w' * 60)", 100)
    assert type(e.value).__name__ == "SandboxOutputTooLarge"


def test_an_uncaught_exception_leaves_the_kernel_cut_with_its_type():
    """Review 1b-1: `raise ValueError(s * 10**8)` went out as one message, past the stream's
    budget before it counted. IPython's custom exception hook cuts its text, keeping the type
    (the kind map and the guided retry read it)."""
    from agents.analysis_agent import stdout_guard
    shown = []

    class Shell:
        def set_custom_exc(self, types, handler):
            self.types, self.handler = types, handler

        def showtraceback(self, exc_tuple, tb_offset=None):
            shown.append(exc_tuple)
    shell = Shell()
    exec(stdout_guard(10**6), {"get_ipython": lambda: shell})
    assert shell.types == (Exception,)
    shell.handler(shell, KeyError, KeyError("k" * 10**6), None)
    etype, value, _ = shown[0]
    assert etype.__name__ == "KeyError" and len(str(value)) == 2000


def test_a_tripped_guard_never_lets_an_earlier_json_line_be_the_result(monkeypatch):
    """Review 1b-1: the model's code prints a JSON line, then its `try` swallows the guard's
    refusal; the footer's print raises, but the earlier line looked like the result."""
    lines = [_stdout('{"partial": 1}\n'),
             _line("error", name="SandboxOutputTooLarge", value="output past", traceback="")]
    result, _ = _run(monkeypatch, lines)
    assert result.output_json is None and result.error_name == "SandboxOutputTooLarge"


def test_a_chart_counts_against_the_budget(monkeypatch):
    """Review 1b-1: e2b turns a result's `chart` into an object, which counted 0 bytes."""
    chart = {"type": "scatter", "title": "t", "x_label": "x", "y_label": "y", "x_unit": None,
             "y_unit": None, "x_ticks": [], "x_tick_labels": [], "x_scale": "linear",
             "y_ticks": [], "y_tick_labels": [], "y_scale": "linear",
             "elements": [{"label": "x" * 1000, "points": []}] * 20}   # e2b's ScatterChart
    result, _ = _run(monkeypatch, [_line("result", chart=chart, is_main_result=False)],
                     budget=10_000)
    assert result.error_name == "SandboxOutputTooLarge"


def test_the_analysis_says_the_budget_in_words(recorded_llm, monkeypatch):
    import agents.analysis_agent as aa
    from agents.errors import SandboxError
    from tests.test_analysis_agent_seam import _session

    async def run_code(code, df_parquet):
        assert "SandboxOutputTooLarge" in code   # the kernel guard runs before the model's code
        return ex.ExecutionResult(stdout="", stderr="", error="past the budget",
                                  error_name="SandboxOutputTooLarge")
    monkeypatch.setattr(aa, "run_code", run_code)
    recorded_llm.responses.append("print(df.to_string())")
    with pytest.raises(SandboxError) as e:
        asyncio.run(aa.run_analysis_agent(_session(), recorded_llm))
    assert e.value.user_message == ("The analysis code produced more than 64 MB of output, so "
                                    "it was stopped. Try a narrower question.")
    assert e.value.retryable


# 1b-3b-1: the executor catches e2b's own errors only (e2b's SandboxException family,
# AuthenticationException and ServiceBusyException outside it, the raw httpx errors
# e2b-code-interpreter re-raises); a bug of ours is never read as "the sandbox failed".
class _Failing(_Sandbox):
    def __init__(self, run=None, write=None, kill=None):
        super().__init__([_stdout('{"ok": 1}\n')])
        self.run_exc, self.write_exc, self.kill_exc, self.files = run, write, kill, self

    async def write(self, path, data):
        if self.write_exc:
            raise self.write_exc

    async def run_code(self, code, **kw):
        if self.run_exc:
            raise self.run_exc
        return await super().run_code(code, **kw)

    async def kill(self):
        self.killed = True
        if self.kill_exc:
            raise self.kill_exc


def _go(monkeypatch, box=None, create_exc=None, frame=False):
    async def create(**_):
        if create_exc:
            raise create_exc
        return box
    monkeypatch.setenv("E2B_API_KEY", "test")
    monkeypatch.setattr(ex.AsyncSandbox, "create", create)
    parquet = None
    if frame:
        buf = io.BytesIO()
        pd.DataFrame({"a": [1, 2]}).to_parquet(buf)
        parquet = buf.getvalue()
    return asyncio.run(ex.run_code("print(1)", parquet))


def test_a_bug_at_create_is_never_read_as_the_sandbox_unavailable(monkeypatch):
    with pytest.raises(TypeError, match="ours"):
        _go(monkeypatch, create_exc=TypeError("ours"))


def test_a_bug_in_the_run_escapes_and_the_sandbox_is_still_killed(monkeypatch):
    from e2b import SandboxException
    box = _Failing(run=TypeError("ours"), kill=SandboxException("kill failed"))
    with pytest.raises(TypeError, match="ours"):   # never hidden by the kill's own error
        _go(monkeypatch, box)
    assert box.killed


def test_a_kill_raising_a_non_e2b_error_keeps_the_runs_result(monkeypatch, caplog):
    """1b-3b-1 audit (carried): a kill raising anything but e2b's errors replaced the run's
    result. The kill is cleanup: whatever it raises is logged, the run's answer stands."""
    import logging
    box = _Failing(kill=RuntimeError("the SDK's own bug"))
    with caplog.at_level(logging.WARNING, logger=ex.log.name):
        result = _go(monkeypatch, box)
    assert result.output_json == '{"ok": 1}' and box.killed
    assert "sandbox kill failed" in caplog.text and "the SDK's own bug" in caplog.text


def test_a_failed_kill_is_logged(monkeypatch, caplog):
    """1b-3b-1 audit (carried): the line had no test; an e2b error at the kill is said, never lost."""
    import logging
    from e2b import SandboxException
    box = _Failing(kill=SandboxException("kill failed"))
    with caplog.at_level(logging.WARNING, logger=ex.log.name):
        result = _go(monkeypatch, box)
    assert result.output_json == '{"ok": 1}'
    assert [(r.levelname, r.getMessage()) for r in caplog.records
            if r.name == ex.log.name] == [("WARNING", "sandbox kill failed")]


def _create_errors():
    import httpx
    from e2b import RateLimitException, SandboxException, ServiceBusyException
    return [ServiceBusyException("503"), RateLimitException("429"), SandboxException("x"),
            httpx.ConnectError("down"),
            Exception("Body of the request is None")]   # e2b/sandbox_async/sandbox_api.py:306


@pytest.mark.parametrize("exc", _create_errors(), ids=lambda e: type(e).__name__)
def test_each_e2b_error_at_create_is_the_sandbox_unavailable(monkeypatch, exc):
    result = _go(monkeypatch, create_exc=exc)
    assert result.error_name == "SandboxUnavailable" and str(exc) in result.error


def test_a_key_e2b_refuses_is_a_setup_problem_never_try_again(monkeypatch):
    """1b-3b-1 review: a refused key read "unavailable right now, try again" and retried."""
    from e2b import AuthenticationException
    for where in ("create", "run"):
        box = _Failing(run=AuthenticationException("401")) if where == "run" else None
        result = _go(monkeypatch, box, create_exc=AuthenticationException("401")
                     if where == "create" else None)
        assert result.error_name == "SandboxNotConfigured", where


def _run_errors():
    import httpx
    from e2b import NotFoundException, RateLimitException, TimeoutException
    return [(TimeoutException("Execution timed out"), "SandboxTimeout"),
            (httpx.ReadTimeout("stalled"), "SandboxUnavailable"),   # the network, not the code
            (httpx.ReadError("reset"), "SandboxUnavailable"),
            (httpx.RemoteProtocolError("closed"), "SandboxUnavailable"),
            (RateLimitException("429"), "SandboxUnavailable"),
            (NotFoundException("sandbox gone"), "SandboxUnavailable")]


@pytest.mark.parametrize("exc,name", _run_errors(), ids=lambda e: type(e).__name__)
def test_each_e2b_error_in_the_run_is_the_sandboxs_never_the_codes(monkeypatch, exc, name):
    """1b-3b-1 review: an outage mid-run read "the analysis code failed" (a re-ask, a paid call)."""
    box = _Failing(run=exc)
    result = _go(monkeypatch, box)
    assert result.error_name == name and box.killed


def test_a_bug_in_the_frame_upload_escapes(monkeypatch):
    box = _Failing(write=TypeError("ours"))
    with pytest.raises(TypeError, match="ours"):
        _go(monkeypatch, box, frame=True)
    assert box.killed


def test_a_failed_upload_of_the_frame_is_the_sandbox_unavailable_never_the_codes_failure(
        monkeypatch):
    """An infrastructure failure: "the code failed" would ask the model for new code (a paid call)."""
    from e2b import SandboxException
    box = _Failing(write=SandboxException("write failed"))
    result = _go(monkeypatch, box, frame=True)
    assert result.error_name == "SandboxUnavailable" and box.killed
