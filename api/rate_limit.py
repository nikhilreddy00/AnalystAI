"""Shared rate limiter singleton — imported by both api.main and route modules
to avoid circular imports while still pointing at the same Limiter instance."""
from slowapi import Limiter
from slowapi.util import get_remote_address
from starlette.requests import Request


def _user_or_ip(request: Request) -> str:
    """Rate-limit per authenticated user, falling back to IP.

    `get_current_user` stashes the verified uid on request.state; because
    FastAPI resolves dependencies before the endpoint (which slowapi wraps),
    it is already set by the time this runs on authenticated routes. Anything
    unauthenticated — /health, a rejected token — still gets IP limiting.
    """
    uid = getattr(request.state, "user_id", None)
    return f"user:{uid}" if uid else get_remote_address(request)


limiter = Limiter(key_func=_user_or_ip)

# Every route that changes something, classified (6c-fixes-1b-2, an allow list: a new route fails
# tests/test_rate_limits.py until it is here). A route that starts a read of a file or an outside
# answer carries its per-user limit (checked against the route's own decorator); any other names
# why it needs none. Limits are per process (slowapi's memory storage): the Dockerfile runs one
# API worker (tests/test_rate_limits.py pins it).
ROUTES: dict[tuple[str, str], str] = {
    ("POST", "/connectors/upload"): "10/minute",    # holds up to 100 MB, then the reader
    ("POST", "/connectors/link"): "10/minute",      # downloads up to 50 MB, then the reader
    ("POST", "/connectors/test"): "10/minute",      # an outbound connection or sign-in a call
    ("POST", "/chat"): "30/minute",                 # a run (its reads), or a dataset switch's read
    ("POST", "/api/imports"): "10/minute",          # a vendor key test, then a refresh
    ("PUT", "/api/imports/{import_id}/key"): "10/minute",   # a vendor key test (no refresh)
    ("POST", "/api/imports/{import_id}/refresh"):
        "no limiter: the store's claim_refresh allows three an hour an import, and a process "
        "runs at most MAX_REFRESHES at once (api/routes/imports.py; others wait their turn)",
    ("POST", "/runs/{run_id}/retry"): "10/minute",  # a run's read again: background, never refused
    ("POST", "/runs/{run_id}/cancel"): "no read: marks the run",
    ("PUT", "/api/imports/{import_id}/window"): "no read: stores the window for the next refresh",
    ("DELETE", "/api/imports/{import_id}"): "no read: deletes the import's row",
    ("POST", "/dashboard/pin"): "no read: stores a chart already made",
    ("POST", "/dashboard/chart-feedback"): "30/minute",   # loads and saves a whole session
    ("DELETE", "/dashboard/{chart_id}"): "no read: deletes a pin",
    ("POST", "/dashboard/latest/filtered"): "60/minute",
    ("PATCH", "/api/datasets/{dataset_id}"): "60/minute",
    ("POST", "/api/datasets/versions/{version_id}/split"): "30/minute",
    ("DELETE", "/api/datasets/{dataset_id}"): "30/minute",
    ("PATCH", "/api/sessions/{session_id}"): "60/minute",
    ("DELETE", "/api/sessions/{session_id}"): "30/minute",
}
# the routes that start a read: each must carry a limit (a reason isn't enough)
READS = {("POST", "/connectors/upload"), ("POST", "/connectors/link"), ("POST", "/connectors/test"),
         ("POST", "/chat"), ("POST", "/api/imports"), ("PUT", "/api/imports/{import_id}/key"),
         ("POST", "/runs/{run_id}/retry")}
# the reads of a file a user sends: a per-IP ceiling too, so many sign-ups from one host can't
# multiply their share of the one reader (security review of 6c-fixes-1b-2)
IP_CAPPED = {("POST", "/connectors/upload"), ("POST", "/connectors/link"), ("POST", "/chat")}

# Per-IP ceiling stacked on top of per-user limits for expensive routes, so one
# client rotating many sign-up accounts can't multiply its quota.
ip_limit = limiter.limit("60/minute", key_func=get_remote_address)
