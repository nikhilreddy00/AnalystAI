"""Audit B4: production never runs on an in-memory store. Development may, and says so."""
import pytest
from cryptography.fernet import Fernet

from api.config import settings
from orchestrator.runner import open_deps

NO_DB = "postgresql+asyncpg://x:y@127.0.0.1:1/none"


@pytest.fixture
def prod(monkeypatch):
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "database_url", NO_DB)
    monkeypatch.setattr(settings, "supabase_url", "https://x.supabase.co")
    monkeypatch.setattr(settings, "encryption_key", Fernet.generate_key().decode())


async def test_the_api_refuses_to_boot_in_production_without_postgres(prod):
    from api.main import app, lifespan
    with pytest.raises(RuntimeError, match="PostgreSQL unavailable in production"):
        async with lifespan(app):
            pass


async def test_a_card_a_killed_api_left_refreshing_says_failed_once_it_starts(prod, monkeypatch):
    """1b-3b-2-3b: the API's start ends the refreshes its dead predecessor left (an OOM kill: the
    card read "refreshing" and the key was locked for 17 minutes, docs/proof/1b-3b-2-2/oom.txt)."""
    from datetime import datetime, timedelta, timezone

    from api.main import app, lifespan
    from orchestrator.runner import in_memory_deps
    from tests.test_workspace_api import _client
    deps = in_memory_deps()
    store = deps.session_store
    rec = await store.create_import("u1", vendor="stripe", account="Acme (test)", test_mode=True,
                                    secrets={"key": "rk_test_" "boot"},
                                    tables={"subscriptions": "S", "invoices": "I"})
    await store.claim_refresh(rec.id, "u1", "dead",
                              datetime.now(timezone.utc) - timedelta(minutes=1))

    async def opened(*a, **k):
        return deps
    monkeypatch.setattr("orchestrator.runner.open_deps", opened)
    async with lifespan(app):
        async with _client(deps) as client:
            card = (await client.get(f"/api/imports/{rec.id}")).json()
    assert card["state"] == "failed", card
    assert all((t["said"] or "").startswith("The refresh was interrupted (the server restarted).")
               for t in card["tables"]), card


async def test_a_store_that_fails_to_end_them_never_stops_the_api_starting(prod, monkeypatch,
                                                                            caplog):
    """1b-3b-2-3b review (pr-test-analyzer 1): ending a dead process's refreshes is best effort; a
    store failing there leaves them to the 17-minute rule, said in the log, and the API starts."""
    from api.main import app, lifespan
    from orchestrator.runner import in_memory_deps
    deps = in_memory_deps()

    async def broken(now):
        raise RuntimeError("store down")
    monkeypatch.setattr(deps.session_store, "end_interrupted_refreshes", broken)

    async def opened(*a, **k):
        return deps
    monkeypatch.setattr("orchestrator.runner.open_deps", opened)
    async with lifespan(app):
        assert app.state.session_store is deps.session_store
    assert "interrupted import refreshes not ended at start" in caplog.text


async def test_the_worker_refuses_to_start_without_postgres_in_any_env(prod, monkeypatch):
    monkeypatch.setattr(settings, "app_env", "development")
    from worker.__main__ import main
    with pytest.raises(RuntimeError, match="PostgreSQL unavailable"):
        await main()


async def test_development_falls_back_to_memory_and_says_so():
    with pytest.warns(UserWarning, match="in memory"):
        deps = await open_deps("development", NO_DB, vector=False)
    assert deps.persistent is False


async def test_health_reports_whether_work_is_saved():
    import httpx

    from api.main import app
    from orchestrator.runner import in_memory_deps
    app.state.deps = in_memory_deps()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://t") as c:
        assert (await c.get("/health")).json()["persistent"] is False


@pytest.fixture
def bad_layer(tmp_path, monkeypatch):
    import semantic_layer
    (tmp_path / "broken.yaml").write_text("tables: [{name: t, source: s.t, primary_key: [x], "
                                          "columns: [{name: y, type: fact}]}]\n")
    monkeypatch.setattr(semantic_layer, "SAMPLE_LAYERS", tmp_path)
    semantic_layer.file_layers.cache_clear()
    yield
    semantic_layer.file_layers.cache_clear()


async def test_an_invalid_flat_file_layer_stops_the_api(prod, bad_layer):
    from api.main import app, lifespan
    with pytest.raises(ValueError, match="invalid semantic layer"):
        async with lifespan(app):
            pass


async def test_an_invalid_flat_file_layer_stops_the_worker(prod, bad_layer):
    from worker.__main__ import main
    with pytest.raises(ValueError, match="invalid semantic layer"):
        await main()


async def test_unreadable_yaml_stops_boot(prod, tmp_path, monkeypatch):
    import semantic_layer
    (tmp_path / "x.yaml").write_text("tables: [unclosed")
    monkeypatch.setattr(semantic_layer, "SAMPLE_LAYERS", tmp_path)
    semantic_layer.file_layers.cache_clear()
    try:
        from worker.__main__ import main
        with pytest.raises(Exception, match="(?i)yaml|scanner|parser|flow"):
            await main()
    finally:
        semantic_layer.file_layers.cache_clear()


def test_the_shipped_layers_are_valid_and_found_from_any_directory(tmp_path, monkeypatch):
    import semantic_layer
    monkeypatch.chdir(tmp_path)   # the worker's cwd needn't be the repo
    semantic_layer.file_layers.cache_clear()
    assert len(semantic_layer.file_layers()) == 7


@pytest.fixture
def bad_pack(tmp_path, monkeypatch):
    import domain_pack
    (tmp_path / "broken.yaml").write_text("domain: x\nsignals: [{a: [r]}]\nroles: {r: {kind: money, "
                                          "headers: [Revenue]}}\n")
    monkeypatch.setattr(domain_pack.pack, "PACKS", tmp_path)
    domain_pack.load_packs.cache_clear()
    yield
    domain_pack.load_packs.cache_clear()


async def test_an_invalid_domain_pack_stops_the_api(prod, bad_pack):
    from api.main import app, lifespan
    with pytest.raises(ValueError, match="invalid domain pack"):
        async with lifespan(app):
            pass


async def test_an_invalid_domain_pack_stops_the_worker(prod, bad_pack):
    from worker.__main__ import main
    with pytest.raises(ValueError, match="invalid domain pack"):
        await main()


def test_the_shipped_packs_are_valid_found_from_any_directory_and_in_the_image(tmp_path, monkeypatch):
    import domain_pack
    from pathlib import Path
    root = Path(__file__).parent.parent
    monkeypatch.chdir(tmp_path)
    domain_pack.load_packs.cache_clear()
    assert "retail" in [p.domain for p in domain_pack.load_packs()]   # any later pack beside it
    if not (root / ".dockerignore").exists():   # mutmut's copy holds the Python sources only
        pytest.skip("no image files in this copy")
    ignored = (root / ".dockerignore").read_text().split()
    assert not {"domain_packs", "domain_packs/", "*.yaml", "domain_pack", "domain_pack/"} & set(ignored)
    assert "COPY . ." in (root / "Dockerfile").read_text()
