"""The API's own ASGI layers, side-effect free to import: api.main installs them (and the process's
logging), and the route tests install the same ones without it (5.8c: importing api.main for its
layers attached the log scrubber to pytest's capture handler, which then dropped exc_info from
every later test's records)."""
from __future__ import annotations

import logging
import math
import time

from fastapi import HTTPException
from fastapi.responses import JSONResponse

from connectors.base import _SCOPE as _credential_scope, credential_scope
from connectors.csv_connector import (MAX_UPLOAD_MB, UNSIGNED, ReaderBusy, reading_for,
                                      request_receive)

logger = logging.getLogger(__name__)
UNEXPECTED = {"detail": "An unexpected error occurred. Please try again."}


class ReadsForRequests:
    """Every request's file reads start UNSIGNED until api.auth.get_current_user names the user:
    a route that reads without it is refused loudly (csv_connector._reader), never read as the
    shared background user, unbounded and untimed (review of 6c-fixes-1b-2). Each request's reads
    also listen on its `receive`, so a client that leaves stops them (1b-3c)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        token = reading_for.set(UNSIGNED)
        listening = request_receive.set(receive)   # a request read stops when its client leaves
        try:
            await self.app(scope, receive, send)
        finally:
            request_receive.reset(listening)
            reading_for.reset(token)


async def rate_limited(request, exc) -> JSONResponse:
    """A route's per-user limit reached (slowapi's RateLimitExceeded): a 429 in words with
    Retry-After (6c-fixes-1b-2). slowapi's own handler said `{"error": "Rate limit exceeded: 10 per
    1 minute"}`, which the frontend (it reads `detail`) showed as "Upload failed", with no
    Retry-After (its headers need every limited route to return a Response)."""
    item = exc.limit.limit
    try:   # (limit, [key, scope]): the identifiers unpacked, as slowapi's own headers do (review:
        hit, ids = request.state.view_rate_limit   # passed as one list, every wait read as 1 s)
        reset, _ = request.app.state.limiter.limiter.get_window_stats(hit, *ids)
        wait = max(1, math.ceil(reset - time.time()))
    except Exception:   # noqa: BLE001 — a slowapi change must not turn every 429 into a 500
        logger.exception("rate limit: its window couldn't be read; the whole window is said")
        wait = item.get_expiry()
    per = item.GRANULARITY.name if item.multiples == 1 else \
        f"{item.multiples} {item.GRANULARITY.name}s"
    return JSONResponse(status_code=429, headers={"Retry-After": str(wait)}, content={
        "detail": f"That's the most for now ({item.amount} a {per}). Try again in "
                  f"{wait} second{'s' * (wait != 1)}."})


async def reader_busy(request, exc: ReaderBusy) -> JSONResponse:
    """The reader's queue couldn't take a request's read now (6c-fixes-1b-2): a 503 in words,
    with when to try again (the frontend reads `detail`)."""
    return JSONResponse(status_code=503, content={"detail": exc.user_message},
                        headers={"Retry-After": str(exc.retry_after)})
MAX_BODY = (MAX_UPLOAD_MB + 1) * 2**20   # the largest file plus its multipart framing
_TOO_LARGE = f"File too large (max {MAX_UPLOAD_MB} MB)"


class CredentialScope:
    """Each request its own credential registry (connectors.base): what one user's connector
    registers never masks another tenant's log lines. Pure ASGI: the route and every task or
    thread it starts run in this context. An error escaping the route is logged and answered
    here, inside the scope: Starlette's 500 handler and uvicorn's traceback run outside it, a
    credential the request registered in plain text (audit pass 2, proven)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        token, started = credential_scope(), False

        async def sending(message):
            nonlocal started
            started = started or message["type"] == "http.response.start"
            await send(message)
        try:
            await self.app(scope, receive, sending)
        except Exception:
            logging.getLogger("api.main").error("unhandled error: %s %s", scope.get("method"),
                                                scope.get("path"), exc_info=True)
            if not started:
                await JSONResponse(UNEXPECTED, status_code=500)(scope, receive, send)
        finally:
            _credential_scope.reset(token)


class BodyLimit:
    """No request body past MAX_BODY reaches the app (5.8c red-team): Starlette spools a whole
    multipart body to disk before a route runs, so a route's own cap fired only after a 10 GB body
    was stored. Refused by its declared length unread, or counted as it streams (no length)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        declared = dict(scope["headers"]).get(b"content-length", b"0")
        if declared.isdigit() and int(declared) > MAX_BODY:
            return await JSONResponse({"detail": _TOO_LARGE}, status_code=413)(scope, receive, send)
        seen = 0

        async def counted():
            nonlocal seen
            message = await receive()
            seen += len(message.get("body", b""))
            if seen > MAX_BODY:   # FastAPI re-raises an HTTPException from its body parse
                raise HTTPException(status_code=413, detail=_TOO_LARGE)
            return message
        await self.app(scope, counted, send)
