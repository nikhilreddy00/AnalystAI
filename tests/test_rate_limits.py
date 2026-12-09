"""Per-user rate limits (6c-fixes-1b-2): every route that changes something is on an allow list
(`api.rate_limit.ROUTES`), each one that starts a read carries its limit and signs its user in, and a
refusal is a 429 in words with Retry-After. Red on 4c1c766: slowapi's handler answered
`{"error": "Rate limit exceeded: 10 per 1 minute"}`, which the frontend (it reads `detail`) showed as
"Upload failed", with no Retry-After; `/connectors/test` had no limit."""
from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.routing import APIRoute
from limits import parse

from api.auth import get_current_user
from api.rate_limit import IP_CAPPED, READS, ROUTES, limiter
from orchestrator.runner import in_memory_deps
from tests.test_workspace_api import _app, _client

ROOT = Path(__file__).resolve().parent.parent
_CHANGES = {"POST", "PUT", "PATCH", "DELETE"}


def _depends_on(dependant, fn) -> bool:
    return any(d.call is fn or _depends_on(d, fn) for d in dependant.dependencies)


def _problems(app: FastAPI) -> list[str]:
    found, out = set(), []
    for r in app.routes:
        if not isinstance(r, APIRoute):
            continue
        for method in r.methods & _CHANGES:
            key = (method, r.path)
            found.add(key)
            if key not in ROUTES:
                out.append(f"unclassified {key}")
                continue
            own = [lim.limit for lim in limiter._route_limits.get(
                f"{r.endpoint.__module__}.{r.endpoint.__name__}", []) if lim.key_func is None
                   or lim.key_func is limiter._key_func]
            said = ROUTES[key]
            if "/" in said.split(":")[0]:
                if own != [parse(said)]:
                    out.append(f"{key} limited {own}, listed {said}")
            elif own:
                out.append(f"{key} has a limit {own}, listed as needing none")
            if key in READS and not (own and _depends_on(r.dependant, get_current_user)):
                out.append(f"{key} starts a read without a limit and a signed-in user")
    out += [f"listed but gone {k}" for k in ROUTES.keys() - found]
    return out


def test_every_route_that_changes_something_is_classified_and_limited_as_listed():
    assert _problems(_app(in_memory_deps())) == []


def test_a_new_route_without_a_place_on_the_list_fails():
    app, router = _app(in_memory_deps()), APIRouter()

    @router.post("/export")
    async def export():
        return {}
    app.include_router(router, prefix="/connectors")
    assert _problems(app) == ["unclassified ('POST', '/connectors/export')"]


def test_a_read_route_that_loses_its_limit_fails(monkeypatch):
    app = _app(in_memory_deps())
    from api.routes import connectors
    name = f"{connectors.link_file.__module__}.{connectors.link_file.__name__}"
    monkeypatch.setitem(limiter._route_limits, name, [])
    assert "('POST', '/connectors/link') starts a read without a limit and a signed-in user" in \
        _problems(app)


async def test_an_eleventh_upload_in_a_minute_is_a_429_in_words_with_when_to_try_again():
    limiter.reset()
    async with _client(in_memory_deps()) as client:
        codes = [(await client.post("/connectors/upload",
                                    files={"file": (f"a{i}.csv", f"a\n{i}\n".encode())}))
                 for i in range(11)]
    assert [r.status_code for r in codes[:10]] == [200] * 10
    r = codes[10]
    assert r.status_code == 429
    wait = int(r.headers["retry-after"])
    # the window's real end: the 11 uploads took seconds (review: the identifiers passed as one
    # list read a key that didn't exist, and every wait was 1 s)
    assert 45 < wait <= 60
    assert r.json()["detail"] == (f"That's the most for now (10 a minute). Try again in {wait} "
                                  f"second{'s' * (wait != 1)}.")


async def test_a_connection_test_is_limited_too():
    limiter.reset()
    body = {"type": "csv", "file_path": "/nowhere.csv"}
    async with _client(in_memory_deps()) as client:
        codes = [(await client.post("/connectors/test", json=body)).status_code for _ in range(11)]
    assert codes == [200] * 10 + [429]


def test_the_lists_name_only_classified_routes_and_the_ip_capped_carry_an_ip_limit():
    from slowapi.util import get_remote_address
    assert READS <= ROUTES.keys() and IP_CAPPED <= READS
    app = _app(in_memory_deps())
    for r in app.routes:
        if isinstance(r, APIRoute) and any((m, r.path) in IP_CAPPED for m in r.methods):
            limits = limiter._route_limits[f"{r.endpoint.__module__}.{r.endpoint.__name__}"]
            assert any(lim.key_func is get_remote_address for lim in limits), r.path


def _limited(hit: str, view):
    from types import SimpleNamespace

    from slowapi.errors import RateLimitExceeded
    from slowapi.wrappers import Limit
    item = parse(hit)
    exc = RateLimitExceeded(Limit(item, lambda r: "k", None, False, None, None, None, 1, False))
    state = SimpleNamespace() if view is None else SimpleNamespace(view_rate_limit=view)
    return SimpleNamespace(state=state, app=SimpleNamespace(state=SimpleNamespace(limiter=limiter))), exc


async def test_a_429_whose_window_cant_be_read_says_the_whole_window_never_a_500():
    import json

    from api.middleware import rate_limited
    request, exc = _limited("10/minute", None)   # another raiser, or slowapi changed
    r = await rate_limited(request, exc)
    assert r.status_code == 429 and r.headers["retry-after"] == "60"
    assert json.loads(r.body)["detail"].endswith("Try again in 60 seconds.")


async def test_a_limit_over_several_units_is_said_with_them():
    import json

    from api.middleware import rate_limited
    request, exc = _limited("3/2 hours", None)
    r = await rate_limited(request, exc)
    assert "(3 a 2 hours)" in json.loads(r.body)["detail"]


def test_the_api_runs_one_worker_so_its_limits_are_the_hosts():
    """slowapi counts in memory, per process: more API workers would each allow the limit."""
    cmd = next(line for line in (ROOT / "Dockerfile").read_text().splitlines()
               if line.startswith("CMD"))
    assert '"--workers", "1"' in cmd


@pytest.mark.parametrize("module", ["api.main", "api.middleware"])
def test_slowapis_own_handler_is_never_installed(module):
    src = (ROOT / (module.replace(".", "/") + ".py")).read_text()
    assert "_rate_limit_exceeded_handler" not in src
