"""
E2B sandbox wrapper. Executes LLM-generated Python code in an isolated environment.
Two untrusted inputs (LLM code + user data) never touch the FastAPI process.

E2B v1.x reads the API key from the E2B_API_KEY environment variable.
We set it explicitly from settings before creating the sandbox.

Data is transferred as CSV (not parquet) because E2B's default Python
environment does not include pyarrow or fastparquet.
"""
from __future__ import annotations

import asyncio
import io
import json
import logging
import os
from dataclasses import dataclass, field

import httpx
from e2b_code_interpreter import (AsyncSandbox, AuthenticationException, SandboxException,
                                  ServiceBusyException, TimeoutException)

from api.config import settings
from memory.session_data import read_frame


# Everything e2b streams back from one run, in bytes (P58-86 (a), 6c-fixes-1b-1), counted per
# message as it arrives. Measured: the widest result a model's code writes for a frame the reader
# admits, `df.describe().to_dict()` over 10,000 columns whose names reach their 2 Mi-character
# total in emoji (JSON escapes each as 12 bytes), is 25.5 MiB; the widest ordinary frame's 2.2 MiB.
# 2x, rounded up to a power of 2. ponytail: e2b builds one message whole before its callback sees
# it, so a single message past the budget is held once (bounded by the sandbox's memory); the
# analysis' kernel guard (analysis_agent.stdout_guard) refuses one such print before it leaves.
OUTPUT_BUDGET = 64 * 2**20

log = logging.getLogger(__name__)

# What e2b raises (1b-3b-1): its SandboxException family (timeouts, rate limits, not found …),
# AuthenticationException and ServiceBusyException (outside that family), and the raw httpx
# errors e2b-code-interpreter re-raises (ReadError, RemoteProtocolError). Anything else is a bug
# of ours or a change in e2b's output format (its parser's KeyError/TypeError/JSONDecodeError):
# it escapes, loud, never read as "the sandbox failed".
E2B_ERRORS = (SandboxException, AuthenticationException, ServiceBusyException, httpx.HTTPError)


class SandboxOutputTooLarge(Exception):
    """The run's output passed OUTPUT_BUDGET: the stream is stopped, nothing of it is kept."""


def _budget() -> dict:
    """e2b's callbacks, one per channel, spending one budget; past it they raise, which ends e2b's
    read of the stream (e2b-code-interpreter 2.11 `_parse_output`: append, then the callback)."""
    left = [OUTPUT_BUDGET]

    def spend(n: int) -> None:
        left[0] -= n
        if left[0] < 0:
            raise SandboxOutputTooLarge(f"output past {OUTPUT_BUDGET:,} bytes")

    def size(v) -> int:   # every field a message carries: text, media, a result's dicts, a chart
        if isinstance(v, str):
            return len(v.encode("utf-8", "replace"))
        if v is None or isinstance(v, bool | int | float):
            return 0
        return len(json.dumps(v, default=lambda o: getattr(o, "__dict__", str(o))))
    return {"on_stdout": lambda m: spend(size(m.line)),
            "on_stderr": lambda m: spend(size(m.line)),
            "on_result": lambda r: spend(sum(size(v) for v in vars(r).values())),
            "on_error": lambda e: spend(size(e.name) + size(e.value) + size(e.traceback))}


@dataclass
class ExecutionResult:
    stdout: str
    stderr: str
    error: str | None
    figures_base64: list[str] = field(default_factory=list)
    output_json: str | None = None  # last stdout line if JSON
    error_name: str | None = None   # the exception's type (KeyError), never its text


def _ensure_api_key() -> None:
    if not os.environ.get("E2B_API_KEY"):
        os.environ["E2B_API_KEY"] = settings.e2b_api_key


def _parquet_to_csv_bytes(df_parquet: bytes) -> bytes:
    """Convert parquet bytes → CSV bytes locally (pyarrow is available here)."""
    df = read_frame(df_parquet)
    buf = io.StringIO()
    df.to_csv(buf, index=False)
    return buf.getvalue().encode("utf-8")


async def run_code(code: str, df_parquet: bytes | None = None) -> ExecutionResult:
    """
    Run Python code inside an isolated E2B sandbox.
    If df_parquet is provided, the DataFrame is available via pd.read_csv('/data/df.csv').
    """
    _ensure_api_key()
    if not os.environ.get("E2B_API_KEY"):
        return ExecutionResult(stdout="", stderr="", error="E2B_API_KEY is not set",
                               error_name="SandboxNotConfigured")

    # BUG-25: Wrap sandbox creation in try/except with clear error message
    try:
        # No internet: generated code can read the uploaded CSV but cannot send it anywhere.
        sandbox = await AsyncSandbox.create(allow_internet_access=False)
    except Exception as exc:
        # e2b's errors, and the one bare Exception its create raises
        # (e2b/sandbox_async/sandbox_api.py: "Body of the request is None"); never a subclass
        if not isinstance(exc, E2B_ERRORS) and type(exc) is not Exception:
            raise
        return _unavailable(exc)

    try:
        if df_parquet:
            csv_bytes = await asyncio.to_thread(_parquet_to_csv_bytes, df_parquet)
            try:
                await sandbox.files.write("/data/df.csv", csv_bytes)
            except E2B_ERRORS as exc:   # infrastructure: never "the code failed" (a re-ask)
                return _unavailable(exc)

        # BUG-40: Add timeout to prevent infinite loops in LLM-generated code
        try:
            execution = await sandbox.run_code(code, timeout=60, **_budget())
        except SandboxOutputTooLarge as exc:   # nothing kept: the caller says the budget
            return ExecutionResult(stdout="", stderr="", error=f"Sandbox output too large: {exc}",
                                   error_name="SandboxOutputTooLarge")
        except E2B_ERRORS as exc:   # the sandbox's failure, never the code's (that is
            if not isinstance(exc, TimeoutException):   # execution.error): no re-ask for it
                return _unavailable(exc)
            return ExecutionResult(stdout="", stderr=str(exc),   # e2b's own: the run's 60 s
                                   error=f"Sandbox execution failed: {type(exc).__name__}: {exc}",
                                   error_name="SandboxTimeout")

        figures: list[str] = []
        for result in execution.results:
            if hasattr(result, "png") and result.png:
                figures.append(result.png)  # already base64

        # each message is a raw chunk with its own newlines (e2b's OutputMessage): joined as is,
        # or a result JSON streamed in chunks got newlines inside it (1b-1)
        stdout = "".join(execution.logs.stdout)
        stderr = "".join(execution.logs.stderr)
        error = str(execution.error) if execution.error else None
        error_name = getattr(execution.error, "name", None) if execution.error else None

        output_json: str | None = None
        # the kernel's guard tripped (analysis_agent.stdout_guard): an earlier JSON line is never
        # the result, whatever the model's `try` swallowed
        if stdout and error_name != "SandboxOutputTooLarge":
            last_line = stdout.strip().split("\n")[-1]
            if last_line.startswith("{") or last_line.startswith("["):
                output_json = last_line

        return ExecutionResult(
            stdout=stdout,
            stderr=stderr,
            error=error,
            figures_base64=figures,
            output_json=output_json,
            error_name=error_name,
        )
    finally:
        try:
            await sandbox.kill()
        # cleanup: nothing it raises hides the run's result or error (e2b ends an idle sandbox);
        # a cancel (BaseException) still goes through
        except Exception:
            log.warning("sandbox kill failed", exc_info=True)


def _unavailable(exc: Exception) -> ExecutionResult:
    """The sandbox couldn't serve the run. A key e2b refuses is a setup problem (no retry can fix
    it), never "unavailable right now"."""
    return ExecutionResult(
        stdout="",
        stderr=str(exc),
        error=f"Code execution sandbox unavailable. Check E2B API key and connectivity. Detail: {exc}",
        error_name="SandboxNotConfigured" if isinstance(exc, AuthenticationException)
        else "SandboxUnavailable",
    )
