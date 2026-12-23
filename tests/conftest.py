import os
import re
import sys
from pathlib import Path

import pytest

from llm.client import RecordedClient, set_client


_MSSQL_ROLES = {"TEST_MSSQL_READER_URL": "db_datareader", "TEST_MSSQL_WRITER_URL": "db_datawriter"}
# Each way a login can write, and its undo (test_every_way_a_sql_server_login_can_write_is_refused).
# The reader's are undone here, at every start: a run killed between a grant and its revoke (the
# mutation gate's timeout) left the reader owning a schema, and every later run failed (5.8b hardening)
MSSQL_CAN_WRITE = [
    ("GRANT INSERT ON dbo.cw_t TO aai_reader", "REVOKE INSERT ON dbo.cw_t FROM aai_reader"),
    ("GRANT UPDATE ON SCHEMA::dbo TO aai_reader", "REVOKE UPDATE ON SCHEMA::dbo FROM aai_reader"),
    ("CREATE ROLE cw_role; GRANT DELETE ON dbo.cw_t TO cw_role; ALTER ROLE cw_role ADD MEMBER aai_reader",
     "ALTER ROLE cw_role DROP MEMBER aai_reader; DROP ROLE cw_role"),
    ("ALTER ROLE db_owner ADD MEMBER aai_reader", "ALTER ROLE db_owner DROP MEMBER aai_reader"),
    ("EXEC('CREATE SCHEMA cw_owned AUTHORIZATION aai_reader')", "DROP SCHEMA cw_owned"),
    ("GRANT IMPERSONATE ON USER::aai_writer TO aai_reader",
     "REVOKE IMPERSONATE ON USER::aai_writer FROM aai_reader"),
    ("GRANT EXECUTE TO aai_reader", "REVOKE EXECUTE FROM aai_reader"),
    # audit pass 2 (security, proven: it granted itself INSERT and wrote; test analyst): the
    # deny list missed these, the allow list refuses anything not a read
    ("ALTER ROLE db_securityadmin ADD MEMBER aai_reader",
     "ALTER ROLE db_securityadmin DROP MEMBER aai_reader"),
    ("ALTER ROLE db_ddladmin ADD MEMBER aai_reader", "ALTER ROLE db_ddladmin DROP MEMBER aai_reader"),
    ("GRANT ALTER ANY ROLE TO aai_reader", "REVOKE ALTER ANY ROLE FROM aai_reader"),
    ("GRANT CREATE SCHEMA TO aai_reader", "REVOKE CREATE SCHEMA FROM aai_reader"),
    ("ALTER AUTHORIZATION ON OBJECT::dbo.cw_t TO aai_reader",
     "ALTER AUTHORIZATION ON OBJECT::dbo.cw_t TO SCHEMA OWNER"),
]


# The tests that measure a read "as the process" run it in a child and print `peak_mb()`, the
# child's own peak. Never ru_maxrss on Linux: it is kept across exec, so a child of a large xdist
# worker starts at the worker's peak (CI: a 0.3 GB read said as 1.6 GB, and a before/after
# delta could read 0 for a real 1 GB; post-merge audit, 5.8b hardening). VmHWM is the new
# process's own; macOS has no /proc and keeps no peak across exec.
PEAK_MB = """
def peak_mb():
    try:
        with open('/proc/self/status') as f:
            return next(int(x.split()[1]) for x in f if x.startswith('VmHWM:')) / 1024
    except OSError:
        import resource
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 2**20
"""


def _mssql_logins(c, text, name: str) -> None:
    """SQL Server (5.8b): the admin URL writes the fixtures; the connector reads with a login that
    can't write (the can-write check refuses any other), and the refusal test needs one that can.
    Both logins are created here from their URLs, so CI and scripts/test_dbs.sh only set URLs."""
    from sqlalchemy.engine import make_url
    for var, role in _MSSQL_ROLES.items():
        if not (url := os.environ.get(var)):
            continue
        login = make_url(url)
        user, pw = login.username, (login.password or "").replace("'", "''")
        # a login is the server's, and every xdist worker of a fresh CI service gets here at once:
        # the one that loses the race to create it carries on (test analyst, audit pass 2)
        c.execute(text(f"BEGIN TRY IF SUSER_ID('{user}') IS NULL CREATE LOGIN [{user}] WITH "
                       f"PASSWORD = '{pw}', CHECK_POLICY = OFF END TRY BEGIN CATCH "
                       "IF ERROR_NUMBER() NOT IN (15025, 15023) THROW; END CATCH"))
        c.execute(text(f"USE [{name}]; IF USER_ID('{user}') IS NULL CREATE USER [{user}] FOR LOGIN "
                       f"[{user}]; ALTER ROLE db_datareader ADD MEMBER [{user}]; "
                       f"ALTER ROLE {role} ADD MEMBER [{user}]; USE master"))
        if var == "TEST_MSSQL_READER_URL":
            from sqlalchemy.exc import DBAPIError
            for _, undo in MSSQL_CAN_WRITE:
                try:
                    c.execute(text(f"USE [{name}]; {undo}; USE master"))
                except DBAPIError:   # nothing to undo
                    c.execute(text("USE master"))
        os.environ[var] = login.set(database=name).render_as_string(hide_password=False)


def _stripped_dyld(environ, platform: str, openssl: Path) -> str | None:
    """Why SQL Server's driver can't load OpenSSL here, or None. test_dbs.sh exports
    DYLD_LIBRARY_PATH for it; macOS drops DYLD_* across a SIP binary (caffeinate, env, sh) put in
    front of python, and the driver then failed every test as conftest's ImportError (P58-58
    recurred in 6c-fixes-1a-r2a: a mutation record wrapped in `caffeinate -i` lost an hour)."""
    if (platform == "darwin" and environ.get("TEST_MSSQL_URL")
            and not environ.get("DYLD_LIBRARY_PATH") and openssl.is_dir()):
        return ("TEST_MSSQL_URL is set but DYLD_LIBRARY_PATH isn't: a SIP binary (caffeinate?) in "
                "front of python dropped it. Hold the Mac awake beside the run "
                "(`caffeinate -i -w <pid>`, scripts/live.py does), never around it (P58-58).")
    return None


OPENSSL3 = Path("/opt/homebrew/opt/openssl@3/lib")


def _reexec_argv(environ, platform: str, argv: list[str], orig_argv: list[str], openssl: Path,
                 executable: str) -> list[str] | None:
    """The argv to run this same pytest again with the OpenSSL path put back, or None. The driver
    dlopens only opt/openssl/lib/libssl.1.1.dylib and libssl.dylib (OpenSSL 4 now, refused), so
    the path must be in the environment when python starts, and every SIP binary in front of it
    drops it (P58-58: caffeinate, then `env -u` and the hook's `#!/usr/bin/env bash`; each fix named
    one wrapper). Only pytest's own main runs again: an xdist worker's argv[0] is `-c` and it
    inherits the path; an embedder (mutmut, mutation.py) would redo its work, so it gets the words.
    AAI_DYLD_REEXEC stops a second run."""
    pytest_main = Path(argv[0]).name == "pytest" or argv[0].endswith("pytest/__main__.py")
    if (pytest_main and not environ.get("AAI_DYLD_REEXEC")
            and _stripped_dyld(environ, platform, openssl)):
        return [executable, *orig_argv[1:]]
    return None


def _without_launcher_main(argv0: str, main_module) -> None:
    """Under mutmut, drops `__main__.__file__`: a spawn or forkserver child (the reader child)
    re-runs it from the parent's cwd, and mutmut's script loads its config there, so a test that
    chdirs killed the record's clean run after the hour-long stats (1b-3d-2, P58-67 recurrence:
    the preflight runs under pytest's main and passed). mutmut forks its own workers, which never
    read it (3.8.1's default `process_isolation = "fork"`; check again if that is ever set)."""
    if Path(argv0).name == "mutmut":
        vars(main_module).pop("__file__", None)


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config):
    """Before any database is touched: the OpenSSL path back (or the refusal in words), then each
    worker's scratch databases, which connect to SQL Server through it."""
    _without_launcher_main(sys.argv[0], sys.modules["__main__"])
    if again := _reexec_argv(os.environ, sys.platform, sys.argv, sys.orig_argv, OPENSSL3,
                             sys.executable):
        # pytest captures fd 1 and 2 by now: an exec under it lost every line (red team probe)
        if capture := config.pluginmanager.getplugin("capturemanager"):
            capture.stop_global_capturing()
        sys.stdout.flush()
        sys.stderr.flush()
        os.execve(sys.executable, again, {**os.environ, "DYLD_LIBRARY_PATH": str(OPENSSL3),
                                          "AAI_DYLD_REEXEC": "1"})
    if why := _stripped_dyld(os.environ, sys.platform, OPENSSL3):
        raise pytest.UsageError(why)
    config.addinivalue_line("markers", "perf: a time bound, run alone with `-m perf` "
                            "(tests/test_perf.py); deselected otherwise")
    for var in ("TEST_PG_URL", "TEST_MYSQL_URL", "TEST_MARIADB_URL",
                "TEST_MSSQL_URL"):   # SQL Server's also points the reader and writer URLs at its database
        _worker_database(var)


def _worker_database(var: str) -> None:
    """Each pytest-xdist worker gets its own scratch database (<db>_gw0, <db>_gw1 …), created on
    first use, so the database tests run in parallel without sharing schemas (CI ran the whole
    suite serially because of them: 22 min). Set before any test module reads the URL.
    MySQL's and MariaDB's are created utf8mb4_bin and SQL Server's Latin1_General_100_BIN2_UTF8, so
    text compares as pandas does (a default `_ci` collation would read 'Acme' and 'ACME' as one)."""
    url, worker = os.environ.get(var), os.environ.get("PYTEST_XDIST_WORKER")
    if not url:
        return
    from sqlalchemy import create_engine, text
    from sqlalchemy.engine import make_url
    base = make_url(url)
    name = f"{base.database}_{worker}" if worker else base.database
    if base.get_backend_name() in ("mysql", "mariadb"):
        # URL.set(database=None) keeps the database: connect to the server's own one instead
        admin = create_engine(base.set(database="mysql"), isolation_level="AUTOCOMMIT")
        with admin.connect() as c:
            c.execute(text(f"CREATE DATABASE IF NOT EXISTS `{name}` "
                           "CHARACTER SET utf8mb4 COLLATE utf8mb4_bin"))
    elif base.get_backend_name() == "mssql":
        admin = create_engine(base.set(database="master"), isolation_level="AUTOCOMMIT")
        with admin.connect() as c:
            c.execute(text(f"IF DB_ID('{name}') IS NULL CREATE DATABASE [{name}] "
                           "COLLATE Latin1_General_100_BIN2_UTF8"))
            _mssql_logins(c, text, name)
    elif worker:
        admin = create_engine(base.set(drivername="postgresql+psycopg", database="postgres"),
                              isolation_level="AUTOCOMMIT")
        with admin.connect() as c:
            if not c.execute(text("select 1 from pg_database where datname = :n"), {"n": name}).first():
                c.execute(text(f'CREATE DATABASE "{name}"'))
    else:
        return
    admin.dispose()
    os.environ[var] = base.set(database=name).render_as_string(hide_password=False)


_NESTED_KEEP = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "VIRTUAL_ENV", "CI",
                "SSL_CERT_FILE")   # LC_ALL wins over LANG; a TLS proxy's CA (1b-3c)


def nested_pytest_env(**extra: str) -> dict[str, str]:
    """The environment of a pytest a test starts (P58-85): an allow list, so the xdist worker's
    id, the shard, the order seed and the database URLs this conftest renamed to <db>_gwN never
    reach it (they made <db>_gwN_gwN databases on every CI server). `extra` is what the child
    needs on purpose, named at its call."""
    keep = {k: v for k, v in os.environ.items() if k in _NESTED_KEEP or k.startswith("UV_")}
    return {**keep, **extra}


# CI's backend job (it sets CI_SHARD) has every database: a test needing one skips locally without
# it, never in CI (audit pass 2: ~42 MySQL tests would have skipped unseen had the URL been lost).
CI_DATABASE_URLS = ("TEST_PG_URL", "TEST_MYSQL_URL", "TEST_MARIADB_URL", "TEST_MSSQL_URL",
                    *_MSSQL_ROLES)
if os.environ.get("CI") and "CI_SHARD" in os.environ:
    if missing := [v for v in CI_DATABASE_URLS if not os.environ.get(v)]:
        raise RuntimeError(f"CI's backend job must set {', '.join(missing)}")


def _hypothesis_profiles() -> None:
    """Property tests (tests/test_properties.py) run derandomized everywhere, so a local run
    finds what CI finds: `ci` extends Hypothesis' own (no database, no deadline; it loads
    itself when CI is set), `deep` is the nightly job, `mutation` the cheap one each mutant
    runs (scripts/mutation.py). HYPOTHESIS_PROFILE picks one. `deep` is random, so it keeps
    its failures in .hypothesis/deep and the next deep run replays them first (retro 5.7b-2a:
    a deep failure scrolled away and never came back)."""
    from hypothesis import HealthCheck, settings
    from hypothesis.database import DirectoryBasedExampleDatabase
    common = {"print_blob": True, "deadline": None,
              # the autouse fixtures only set constants (today, a key), never per-example state
              "suppress_health_check": [HealthCheck.function_scoped_fixture, HealthCheck.too_slow]}
    settings.register_profile("ci", settings.get_profile("ci"), max_examples=25, **common)
    settings.register_profile("dev", max_examples=25, derandomize=True, database=None, **common)
    settings.register_profile("deep", max_examples=500, derandomize=False,
                              database=DirectoryBasedExampleDatabase(".hypothesis/deep"), **common)
    settings.register_profile("mutation", max_examples=5, derandomize=True, database=None, **common)
    default = "ci" if os.environ.get("CI") else "dev"
    settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE") or default)


_hypothesis_profiles()


def pytest_sessionstart(session):
    """Under a mutation run's mutant on Linux, the test process may add ANALYSTAI_MUTANT_MEMORY
    bytes past what its fork started with: a mutant that grows a list forever fails its test
    with MemoryError, never the kernel's OOM kill (-9, which the record refuses: 1b-v-m m2 on
    AWS). The hard limit stays, so the file reader's child still sets its own. Inert elsewhere."""
    extra = os.environ.get("ANALYSTAI_MUTANT_MEMORY")
    if extra and "__mutmut_" in os.environ.get("MUTANT_UNDER_TEST", "") and sys.platform == "linux":
        import resource
        with open("/proc/self/status") as f:
            kb = next(int(ln.split()[1]) for ln in f if ln.startswith("VmData:"))
        resource.setrlimit(resource.RLIMIT_DATA, (kb * 1024 + int(extra),
                                                  resource.getrlimit(resource.RLIMIT_DATA)[1]))


def pytest_runtest_logreport(report):
    """Under a mutation run's mutant (scripts/mutation.py run_mutants), a test the hang bound or
    the memory bound stopped names its mutant in ANALYSTAI_HANG_LOG: a hang and a slow equivalent
    both read as a kill to mutmut, so a human reads these before a record (PR #40 review). Inert
    elsewhere."""
    log, mutant = os.environ.get("ANALYSTAI_HANG_LOG"), os.environ.get("MUTANT_UNDER_TEST", "")
    repr_ = str(report.longrepr)
    if log and "__mutmut_" in mutant and report.failed and ("Timeout (>" in repr_
                                                             or "MemoryError" in repr_):
        with open(log, "a") as f:
            f.write(mutant + "\n")


# Nightly fix (P58-107, 2nd): the ini's 900 s is 3× the slowest call at the `ci` profile's 25
# examples; a Hypothesis test drawing more gets that per example, capped so a hang still fails
# with its stack inside the backend job's timeout-minutes (ci.yml). The cap: 3× the slowest deep
# call measured on CI, by the nightly fix's dispatch run (docs/proof/nightly/nightly.txt):
# 3 × 3,041.54 s, rounded up to 5 min
PROPERTY_CAP_S = 9300


def _property_bound(ini_s: float, own_n: int, ci_n: int, cap_s: float) -> float | None:
    return min(ini_s * own_n / ci_n, cap_s) if own_n > ci_n else None


def _bound_property_tests(config, items) -> None:
    """Each Hypothesis test drawing more than `ci` does gets its scaled bound. Its own count, not
    the profile's: `@settings(max_examples=3)` draws 3 under `deep` too. A bound given by hand
    (`--timeout`, PYTEST_TIMEOUT: mutation.py's) wins, as a marker would outrank it."""
    if (not config.pluginmanager.hasplugin("timeout") or config.getvalue("timeout") is not None
            or os.environ.get("PYTEST_TIMEOUT")):
        return
    # no ini bound (a nested pytest loading this conftest outside the repo: mutation's mutants)
    if not (ini := config.getini("timeout")):
        return
    from hypothesis import settings
    ci_n = settings.get_profile("ci").max_examples
    ini_s = float(ini)
    for item in items:
        fn = getattr(item, "function", None)
        own = getattr(fn, "_hypothesis_internal_use_settings", None)
        if getattr(fn, "is_hypothesis_test", False) and own is None:
            # Hypothesis' own attribute (pinned version): renamed, every bound would fall back
            # to 900 s silently and the nightly time out again
            raise pytest.UsageError(f"{item}: a Hypothesis test without _hypothesis_internal_use_settings")
        if own and (bound := _property_bound(ini_s, own.max_examples, ci_n, PROPERTY_CAP_S)):
            item.add_marker(pytest.mark.timeout(bound))


def pytest_collection_modifyitems(config, items):
    """TEST_ORDER_SEED=<n>: the tests in a shuffled order (CI's nightly job): a test that passes
    only after another one created its state fails here first (retro 2026-11-06: the purge-table
    test). The same seed in every xdist worker, so they agree on the order.
    CI_SHARD=i/n (CI's backend matrix): this job runs every n-th test from the i-th. By test,
    not by file: the slow cross-domain tests are spread over many files.
    `perf` tests run only when `-m` names perf (a word, so `-m perfect` doesn't): a time bound
    under the suite's load measures the load (R14)."""
    _bound_property_tests(config, items)
    if "perf" not in re.findall(r"\w+", config.option.markexpr or ""):
        perf = [t for t in items if t.get_closest_marker("perf")]
        if perf:
            config.hook.pytest_deselected(items=perf)
            items[:] = [t for t in items if not t.get_closest_marker("perf")]
    if seed := os.environ.get("TEST_ORDER_SEED"):
        import random
        random.Random(seed).shuffle(items)
        print(f"test order shuffled, TEST_ORDER_SEED={seed}")
    if not (shard := os.environ.get("CI_SHARD")):
        return
    i, n = map(int, shard.split("/"))
    config.hook.pytest_deselected(items=[t for k, t in enumerate(items) if k % n != i])
    items[:] = items[i::n]


@pytest.fixture(autouse=True)
def _no_log_scrubber_left_behind():
    """P58-42 (5.8c, twice): importing api.main installs the log scrubber on every root handler,
    pytest's capture handlers among them, and it drops exc_info: a later test reading a logged
    traceback failed, in one process only (mutmut's ordered run; CI's shards hid it). A test that
    wants the scrubber adds it to its own handler."""
    import logging
    yield
    from api.logging_scrub import ScrubFilter
    for handler in logging.getLogger().handlers:
        handler.filters[:] = [f for f in handler.filters if not isinstance(f, ScrubFilter)]


@pytest.fixture(autouse=True)
def recorded_llm(tmp_path, monkeypatch):
    """Every test runs against an empty RecordedClient — a real model call is impossible.
    Tests that need LLM output append to `recorded_llm.responses`."""
    from api.config import settings
    monkeypatch.setattr(settings, "trace_dir", str(tmp_path / "traces"))
    client = RecordedClient()
    set_client(client)
    yield client
    set_client(None)


def signed_in(uid: str):
    """A route test's stand-in for api.auth.get_current_user: async and setting who the request's
    file reads are for, as the real one does (a sync lambda left them the background user's)."""
    from api.auth import UserProfile
    from connectors.csv_connector import reading_for

    async def user() -> UserProfile:
        reading_for.set((uid, True))
        return UserProfile(uid=uid)
    return user


@pytest.fixture(autouse=True, scope="session")
def reader_lock(tmp_path_factory):
    """Each xdist worker its own host read lock (6c-fixes-1b-2): the gate's flock is one a host,
    so the workers of `-n 8` (and a dev server beside them) would otherwise take turns."""
    from api.config import settings
    old = settings.reader_lock_path
    settings.reader_lock_path = str(tmp_path_factory.mktemp("reader") / "reader.lock")
    yield settings.reader_lock_path
    settings.reader_lock_path = old


@pytest.fixture(autouse=True)
def run_env():
    """Every test gets its own run env (event sink + in-memory frame), as the worker sets one
    per run. Tests read `run_env.events` and put a frame in `run_env.frame`."""
    import asyncio

    from orchestrator.graph import RunEnv, run_env as var
    env = RunEnv(events=asyncio.Queue())
    token = var.set(env)
    yield env
    var.reset(token)


@pytest.fixture(autouse=True)
def encryption_key(monkeypatch):
    """A fixed key, as production always has one (the API and the worker refuse to start
    without). PHI pseudonyms refuse an empty key; no test may pin a pseudonym made with it."""
    from api.config import settings
    if not settings.encryption_key:
        monkeypatch.setattr(settings, "encryption_key", "dGVzdC1maXhlZC1rZXktZm9yLXBzZXVkb255bXMtMTI=")


@pytest.fixture(autouse=True)
def no_throttle_wait(monkeypatch):
    """Shopify's throttle is waited out in no test (5.8c gate: a mutant reading every answer as
    a throttle slept 2 s × 30 in each test reaching `_gql`, a timeout, not a kill)."""
    monkeypatch.setattr("connectors.imports.THROTTLE_WAIT_S", 0)
    monkeypatch.setattr("connectors.imports.SERVER_WAIT_S", 0)


@pytest.fixture(autouse=True)
def mutant_caches():
    """Under mutmut (scripts/mutation.py) each mutant runs in a process forked after the clean
    tests: a result cached then (packs, memoised spell dates, built datasets) was computed by
    the unmutated code and would hide the mutant. Clear every cache before each test there."""
    if os.environ.get("MUTANT_UNDER_TEST"):
        import sys
        import domain_pack
        domain_pack._MEMO.clear()
        for name, mod in list(sys.modules.items()):
            if name == "domain_pack" or name.startswith(("domain_pack.", "tests.")):
                for v in list(vars(mod).values()):
                    if callable(getattr(v, "cache_clear", None)):
                        v.cache_clear()


@pytest.fixture(autouse=True)
def today(monkeypatch):
    """Today is the generators' extract date (agents.utils.today): an HR exit dated after it
    is not yet one, so a test's answer never changes with the calendar."""
    monkeypatch.setenv("ANALYSTAI_TODAY", "2026-11-01")
