import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from slowapi.errors import RateLimitExceeded

from api.config import settings
from api.middleware import (UNEXPECTED, BodyLimit, CredentialScope, ReadsForRequests,
                            rate_limited, reader_busy)
from api.logging_scrub import install as _scrub_logs
from api.rate_limit import limiter
from connectors.csv_connector import ReaderBusy

# Surface application INFO logs (intent classification, status changes, etc.).
# Without this the root logger defaults to WARNING and our logger.info() calls
# in the orchestrator are silently dropped.
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
_scrub_logs()   # every log line is scrubbed of PII before it is written


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Fail fast: with these unset every token is rejected / secrets can't be
    # stored safely, and the failure would otherwise only show up as 401s.
    missing = [n for n in ("supabase_url", "encryption_key") if not getattr(settings, n)]
    if missing:
        raise RuntimeError(f"Required settings not set: {', '.join(n.upper() for n in missing)}")

    # ADR-0003: an invalid semantic layer stops the boot instead of failing every SQL question.
    from semantic_layer import configured_layer, file_layers
    configured_layer()
    file_layers()   # Phase 5.5: the flat-file layers too (semantic_layers/*.yaml)
    from domain_pack import load_packs
    load_packs()    # Phase 5.7: the domain packs (domain_packs/*.yaml), same rule

    # every upload is read in a child the OS bounds (P58-39): its forkserver starts now, not on
    # the first upload
    from connectors.csv_connector import start_reader
    start_reader()

    # Bootstrap on-disk artifact dir for per-session parquet cache.
    from pathlib import Path
    Path(settings.session_data_dir).mkdir(parents=True, exist_ok=True)

    # Sessions, runs and checkpoints: Postgres, or memory in development (audit B4: production
    # refuses to start without it). The vector store degrades gracefully.
    from orchestrator.runner import open_deps, work
    deps = await open_deps(settings.app_env, settings.database_url)
    app.state.deps = deps
    app.state.session_store = deps.session_store
    app.state.vector_store = deps.vector_store
    app.state.run_store = deps.run_store

    # import refreshes run in this one API process (the image runs one), so a refresh still
    # "refreshing" now belonged to a process that died (an OOM kill): ended as interrupted at
    # once, never a locked key for the 17-minute deadline (1b-3b-2-3b). A store that fails here
    # leaves them to that deadline; the API still starts.
    try:
        import datetime as dt
        if ended := await deps.session_store.end_interrupted_refreshes(
                dt.datetime.now(dt.timezone.utc)):
            logging.getLogger(__name__).warning(
                "ended %d import refresh(es) a stopped API left running", ended)
    except Exception:
        logging.getLogger(__name__).exception("interrupted import refreshes not ended at start")

    # Development runs the worker in-process (required in memory mode); production runs
    # `python -m worker` as its own service. Two workers on one Postgres queue are safe.
    stop = asyncio.Event()
    embedded = None
    if settings.app_env != "production":
        embedded = asyncio.create_task(work(deps, stop, concurrency=settings.worker_concurrency))

    yield

    stop.set()
    if embedded:
        await embedded
    # import refreshes say "interrupted" while the store is still open (silent-failure hunt 2)
    if running := list(getattr(app.state, "import_tasks", ())):
        for task in running:
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)
    for close in deps.closers:
        await close()


app = FastAPI(
    title="AnalystAI",
    description="Multi-agent AI system that replaces a data analyst",
    version="0.1.0",
    lifespan=lifespan,
)

app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, rate_limited)

_UNEXPECTED = UNEXPECTED
_CredentialScope = CredentialScope   # the names tests/test_secret_sinks.py reads

app.add_middleware(CredentialScope)
app.add_middleware(ReadsForRequests)
app.add_middleware(BodyLimit)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ── Routes ─────────────────────────────────────────────────────────────────────
from api.routes import chat, dashboard, connectors, datasets, imports, runs, sessions  # noqa: E402

app.include_router(chat.router, prefix="/chat", tags=["chat"])
app.include_router(dashboard.router, prefix="/dashboard", tags=["dashboard"])
app.include_router(connectors.router, prefix="/connectors", tags=["connectors"])
app.include_router(sessions.router, prefix="/api/sessions", tags=["sessions"])
app.include_router(datasets.router, prefix="/api/datasets", tags=["datasets"])
app.include_router(runs.router, prefix="/runs", tags=["runs"])
app.include_router(imports.router, prefix="/api/imports", tags=["imports"])


app.add_exception_handler(ReaderBusy, reader_busy)


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(status_code=500, content=_UNEXPECTED)


@app.get("/health")
async def health():
    # persistent=False: development without Postgres; the UI shows a "not saved" banner.
    deps = getattr(app.state, "deps", None)
    return {"status": "ok", "env": settings.app_env, "persistent": bool(deps and deps.persistent)}
