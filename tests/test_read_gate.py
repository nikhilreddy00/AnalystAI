"""The read gate (6c-fixes-1b-2, U7): one reader child per lock file, fair across users. In a process,
reads take turns FIFO per user and round-robin between users; across the processes sharing the lock
(a bare host's API and worker, on `session_data`; under compose, each container its own: 1b-3d-2),
an flock on one file. Each test here was red on 4c1c766 (one read at a time an
event loop, FIFO across users, no host lock)."""
from __future__ import annotations

import asyncio
import fcntl
import inspect
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from connectors import csv_connector as cc
from tests.conftest import nested_pytest_env

ROOT = Path(__file__).resolve().parent.parent


def _quick(content, suffix):
    time.sleep(0.2)
    return pd.DataFrame({"a": [1]}), {}


def _mark(content, suffix):
    """Writes when it read, by whom: `<log>|<tag>`."""
    log, tag = content.decode().split("|")
    start = time.time()
    time.sleep(0.4)
    with open(log, "a") as f:
        f.write(f"{tag} {start} {time.time()}\n")
    return pd.DataFrame({"a": [1]}), {}


async def _read_as(user: str, tag: str, order: list) -> None:
    cc.reading_for.set((user, False))
    await cc.read_untrusted(b"x", ".csv", _target=_quick)
    order.append(tag)


async def test_users_take_turns_never_one_users_queue_first():
    """A1 reading, then A2, A3 and B1 queued in that order: B1 goes next (old: A1 A2 A3 B1)."""
    order: list = []
    tasks = []
    for user, tag in (("a", "A1"), ("a", "A2"), ("a", "A3"), ("b", "B1")):
        tasks.append(asyncio.ensure_future(_read_as(user, tag, order)))
        await asyncio.sleep(0.05)
    await asyncio.gather(*tasks)
    assert order == ["A1", "B1", "A2", "A3"]


async def test_a_user_who_leaves_the_queue_frees_its_place():
    order: list = []
    first = asyncio.ensure_future(_read_as("a", "A1", order))
    await asyncio.sleep(0.05)
    gone = asyncio.ensure_future(_read_as("b", "B1", order))
    then = asyncio.ensure_future(_read_as("c", "C1", order))
    await asyncio.sleep(0.05)
    gone.cancel()
    await asyncio.gather(first, then)
    with pytest.raises(asyncio.CancelledError):
        await gone
    assert order == ["A1", "C1"] and not cc._turns().waiting


_TWO_READERS = """
import asyncio, sys, time
from connectors import csv_connector as cc
from tests.test_read_gate import _mark

async def main(log, tag, at):
    await asyncio.sleep(max(0.0, at - time.time()))
    for _ in range(3):
        await cc.read_untrusted(f"{log}|{tag}".encode(), ".csv", _target=_mark)

if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], sys.argv[2], float(sys.argv[3])))
"""


def test_two_processes_on_one_host_never_read_at_once_and_take_turns(tmp_path):
    """The API and the worker: one child at a time between them, and neither gets more than two
    turns in a row while the other waits (red on 4c1c766: the two read at once)."""
    script, log = tmp_path / "reader.py", tmp_path / "reads.log"
    script.write_text(_TWO_READERS)
    env = nested_pytest_env(READER_LOCK_PATH=str(tmp_path / "reader.lock"), PYTHONPATH=str(ROOT))
    at = time.time() + 4   # both past their imports before either reads
    procs = [subprocess.Popen([sys.executable, str(script), str(log), tag, str(at)], cwd=ROOT,
                              env=env) for tag in ("api", "worker")]
    assert [p.wait(90) for p in procs] == [0, 0]
    reads = sorted((float(s), float(e), tag) for tag, s, e in
                   (line.split() for line in log.read_text().splitlines()))
    assert len(reads) == 6
    assert all(b[0] >= a[1] for a, b in zip(reads, reads[1:])), reads   # never two at once
    tags = [t for _, _, t in reads]
    for i in range(len(tags) - 2):   # three in a row only once the other is done
        if tags[i] == tags[i + 1] == tags[i + 2]:
            assert tags.count("api" if tags[i] == "worker" else "worker") == tags[:i].count(
                "api" if tags[i] == "worker" else "worker"), tags


_HOLDER = """
import fcntl, os, sys, time
fd = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT, 0o600)
fcntl.flock(fd, fcntl.LOCK_EX)
print("held", flush=True)
time.sleep(120)
"""


async def test_a_process_killed_holding_the_lock_lets_the_next_read_go(reader_lock):
    """The kernel drops a dead process's flock (red on 4c1c766: the read never waited for it)."""
    holder = subprocess.Popen([sys.executable, "-c", _HOLDER, reader_lock], stdout=subprocess.PIPE,
                              text=True)
    try:
        assert holder.stdout.readline().strip() == "held"
        reading = asyncio.ensure_future(cc.read_untrusted(b"a\n1\n", ".csv"))
        await asyncio.sleep(1)
        assert not reading.done()   # waiting on the other process's read
        os.kill(holder.pid, signal.SIGKILL)
        df, _ = await asyncio.wait_for(reading, 30)
        assert len(df) == 1
    finally:
        holder.kill()
        holder.wait()


async def test_a_caller_that_leaves_while_waiting_for_the_host_frees_the_process(reader_lock):
    """Waiting on another process's lock is polled on the loop: a cancel ends it at once and the
    process's next read goes when the lock does."""
    fd = os.open(reader_lock, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        reading = asyncio.ensure_future(cc.read_untrusted(b"a\n1\n", ".csv"))
        await asyncio.sleep(0.5)
        t = time.monotonic()
        reading.cancel()
        with pytest.raises(asyncio.CancelledError):
            await reading
        assert time.monotonic() - t < 1
        nxt = asyncio.ensure_future(cc.read_untrusted(b"a\n1\n", ".csv"))
        await asyncio.sleep(0.3)
        assert not nxt.done()
    finally:
        os.close(fd)
    df, _ = await asyncio.wait_for(nxt, 30)
    assert len(df) == 1


def test_a_bare_hosts_lock_is_on_the_volume_the_api_and_the_worker_share(monkeypatch):
    """Unset, the lock is on session_data: on a bare host (the api and the worker as plain
    processes) one child runs a host. 1b-3d-2: compose sets each container its own (below)."""
    from api.config import settings
    monkeypatch.setattr(settings, "reader_lock_path", "")
    monkeypatch.setattr(settings, "session_data_dir", "/data/session")
    assert cc._lock_path() == Path("/data/session/reader.lock")
    services = _compose()["services"]
    assert [s for s, v in services.items()
            if "./session_data:/app/session_data" in v.get("volumes", [])] == ["api", "worker"]


@pytest.mark.parametrize("service", ["api", "worker"])
def test_each_container_reads_under_its_own_lock(service):
    """K1 (the user, 2026-12-22): one reader child per container, the unit each mem_limit is
    sized for (1b-3b-2-4), so an upload never waits behind a run's read. The lock is in the
    container's own /tmp, on no volume another container mounts."""
    spec = _compose()["services"][service]
    env = dict(e.split("=", 1) for e in spec["environment"])
    lock = env.get("READER_LOCK_PATH", "")
    assert lock == "/tmp/reader.lock", f"{service} reads under {lock or 'the shared default'}"
    targets = [v.split(":")[1] for v in spec.get("volumes", [])]
    assert not any(lock.startswith(t.rstrip("/") + "/") for t in targets), targets


def _compose() -> dict:
    """docker-compose.yml as compose reads it (YAML): one reading for every test of it."""
    import yaml
    return yaml.safe_load((ROOT / "docker-compose.yml").read_text())


def _bytes(size) -> int:
    """A compose memory size (`512m`, `5g`, bytes) in bytes."""
    text = str(size).strip().lower().removesuffix("b")
    unit = {"k": 2**10, "m": 2**20, "g": 2**30}.get(text[-1:], 1)
    return int(float(text.rstrip("kmg")) * unit)


MiB = 2**20
# The host is the sum of every limit plus what the host itself holds, rounded up to a whole GiB
# (1b-3b-2-4; README: "plan 14 GiB", "16 GiB with institutional memory"). Measured in colima
# (docs/proof/1b-3b-2-4/rss.txt), each service's own cgroup under its worst load, the held bytes
# (anon + shmem + kernel + sock) plus mmapped files for qdrant and ollama:
HOST_OWN = 455 * MiB           # the VM's kernel, dockerd and containerd beside the containers
PEAKS = {
    "worker": 2401 * MiB,      # 4 runs of a 100 MB CSV queued at WORKER_CONCURRENCY 2
    "frontend": 89 * MiB,      # the prebuilt image's `next start` under 200 page loads
    "qdrant": 244 * MiB,       # 10,000 stored reports + filtered searches (50,000: 1,344 MiB)
    "ollama": 401 * MiB,       # nomic-embed-text loaded, 8 max-context embeddings at once
}
MEMORY = ("qdrant", "ollama")  # institutional memory: the opt-in `memory` profile
HOST = 14 * 2**30
HOST_WITH_MEMORY = 16 * 2**30


@pytest.mark.parametrize("service", list(_compose()["services"]))
def test_every_compose_service_has_a_memory_limit(service):
    """1b-3b-2-2: a service past its limit is killed inside its own container, so the kernel's
    OOM killer never picks Postgres for the API's refreshes or reads."""
    assert "mem_limit" in _compose()["services"][service], f"{service} has no mem_limit"


def test_every_memory_limit_is_real_and_no_swap_runs_past_it():
    """Each limit compose sets, whichever Part set it (never an xfail: a half-done limit on a
    service still waiting for its Part fails here): above zero (Docker reads 0 as none), and swap
    equal to it (a host with swap would otherwise let the container run past it, and thrash)."""
    limited = {s: v for s, v in _compose()["services"].items() if "mem_limit" in v}
    assert "postgres" in limited   # no vacuous pass
    for s, v in limited.items():
        assert _bytes(v["mem_limit"]) > 0, f"{s}'s limit is no limit"
        assert _bytes(v.get("memswap_limit", 0)) == _bytes(v["mem_limit"]), \
            f"{s} may swap past its limit"


def test_postgres_limit_holds_what_its_own_settings_let_it_use():
    """Measured 88 MiB under a refresh at ROW_CAP (docs/proof/1b-3b-2-2/rss.txt); its own
    settings can use more: shared_buffers 128 MB, 60 pooled connections (api and worker, two
    engines each, SQLAlchemy's 5 + 10) at ~14 MB (a backend and a sort's work_mem), and
    autovacuum's 3 workers x 64 MB. Past its limit a backend is killed and Postgres resets every
    connection (security review, silent-failure hunt)."""
    own = 128 * 2**20 + 60 * 14 * 2**20 + 3 * 64 * 2**20
    assert _bytes(_compose()["services"]["postgres"]["mem_limit"]) >= own


def test_postgres_is_the_last_container_the_hosts_oom_killer_picks():
    """Every service has its limit (1b-3b-2-4), yet the host itself can still run out (its own
    processes, a host smaller than the README's): the kernel then kills the process with the
    highest score. Postgres's score is set below every other service's, so the API (or the
    worker) goes first and the store stays up. Not -1000: that would make Postgres unkillable
    even inside its own limit."""
    services = _compose()["services"]
    pg = services["postgres"].get("oom_score_adj", 0)
    assert -1000 < pg < min(v.get("oom_score_adj", 0) for s, v in services.items()
                            if s != "postgres"), pg


def test_the_apis_memory_limit_holds_its_reads_and_max_refreshes_at_their_measured_peaks():
    """The API's limit holds what it is measured to hold at once, with 20 % to spare: the idle
    process (its reader forkserver included), the busiest ordinary upload case (the one reader
    child and the files waiting for it) and MAX_REFRESHES refreshes, each at its share (measured
    in colima, docs/proof/1b-3b-2-3b/rss.txt; never the bounds _READ_DATA + _QUEUE_BYTES, which
    alone fill the host). Raising MAX_REFRESHES without the limit fails here; the host holding
    it beside every other limit is test_the_host_is_the_sum_of_every_limit."""
    services = _compose()["services"]
    assert "mem_limit" in services["api"], "api has no mem_limit"
    from api.routes.imports import API_IDLE, MAX_REFRESHES, REFRESH_SHARE, UPLOAD_PEAK
    api = _bytes(services["api"]["mem_limit"])
    need = API_IDLE + UPLOAD_PEAK + MAX_REFRESHES * REFRESH_SHARE
    assert api >= 1.2 * need, (api, need)


@pytest.mark.parametrize("service", list(PEAKS))
def test_each_limit_is_three_times_its_measured_peak(service):
    """1b-3b-2-4: worker, frontend, qdrant and ollama each hold 3x the most they were measured
    to hold under their worst load (Postgres's limit is its settings' budget, the API's its
    measured sum at 1.2x: the tests above)."""
    assert _bytes(_compose()["services"][service]["mem_limit"]) >= 3 * PEAKS[service]


def _limits(services, *, memory: bool) -> int:
    return sum(_bytes(v["mem_limit"]) for s, v in services.items()
               if memory or "memory" not in v.get("profiles", ()))


def test_the_host_is_the_sum_of_every_limit():
    """The README's host holds every limit plus the host's own (the old "1 GiB for the rest of
    the stack" held none of the four services it stood for: 1b-3b-2-4), and is the smallest
    whole GiB that does, with and without institutional memory."""
    services = _compose()["services"]
    for memory, host in ((False, HOST), (True, HOST_WITH_MEMORY)):
        need = _limits(services, memory=memory) + HOST_OWN
        assert host - 2**30 < need <= host, (memory, need / 2**30)


def test_institutional_memory_is_opt_in_and_nothing_waits_for_it():
    """Qdrant and Ollama run only under `--profile memory` (the app already runs without them:
    orchestrator/runner.py open_deps); a service that waits for them must not need them, or a
    plain `docker compose up` refuses to start."""
    services = _compose()["services"]
    assert {s for s, v in services.items() if v.get("profiles")} == set(MEMORY)
    assert all(services[s]["profiles"] == ["memory"] for s in MEMORY)
    users = [s for s, v in services.items() if "QDRANT_HOST=qdrant" in v.get("environment", [])]
    assert sorted(users) == ["api", "worker"], users
    for s in users:
        # each process reads memory once, at its start (open_deps): one that starts before
        # Qdrant and Ollama are ready runs without it for its life (review: silent-failure 1,
        # code-review 2)
        for d in MEMORY:
            assert services[s]["depends_on"][d] == {"condition": "service_healthy",
                                                    "required": False}, (s, d)


def test_memory_is_ready_only_once_the_model_answers_and_never_on_the_network():
    """A healthcheck the image can run (neither image has curl: the old checks never passed),
    and Ollama's only passes with the embedding model pulled, or memory would look on while
    every embedding fails (review: silent-failure 4). Their ports are the host's loopback only,
    as Postgres's: neither has a password (review: security 1)."""
    from api.config import Settings
    services = _compose()["services"]
    for s in MEMORY:
        assert "curl" not in str(services[s]["healthcheck"]["test"]), s
        assert all(str(p).startswith("127.0.0.1:") for p in services[s]["ports"]), s
    model = Settings.model_fields["embedding_model"].default
    assert services["ollama"]["healthcheck"]["test"] == ["CMD", "ollama", "show", model]


# each served service's healthcheck runs a binary its own image has (P58-118: qdrant's and ollama's
# called curl, which neither has, and never passed); the worker serves nothing: the compose check
# holds it to running with no restart
HEALTH_BINARY = {"postgres": "pg_isready", "qdrant": "bash", "ollama": "ollama",
                 "api": "python", "frontend": "wget"}


def test_every_served_service_answers_its_healthcheck_with_a_binary_its_image_has():
    services = _compose()["services"]
    assert {s for s, v in services.items() if "healthcheck" in v} == set(HEALTH_BINARY)
    for s, binary in HEALTH_BINARY.items():
        test = services[s]["healthcheck"]["test"]
        first = test[1].split()[0] if test[0] == "CMD-SHELL" else test[1]
        assert first == binary, (s, test)
    for s in ("api", "frontend"):   # busybox wget resolves localhost to ::1, the servers bind v4
        assert "http://127.0.0.1:" in str(services[s]["healthcheck"]["test"]), s


def test_ci_starts_the_whole_compose_stack_on_every_run():
    """P58-118: every compose test read YAML and none ran it, so a stack that never started stayed
    green. CI's `compose` job builds and starts it (scripts/compose_check.sh) on every run: no
    `if:`, no path filter (the api's build context is the whole repo)."""
    import yaml
    ci = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())
    job = ci["jobs"]["compose"]
    assert "if" not in job and job["timeout-minutes"] <= 30
    assert [s.get("run") for s in job["steps"] if "run" in s] == ["bash scripts/compose_check.sh"]
    checkout = job["steps"][0]
    assert checkout["uses"].startswith("actions/checkout@") and "@v" not in checkout["uses"]
    assert checkout["with"]["persist-credentials"] is False
    for event in ("push", "pull_request"):
        assert not (ci[True].get(event) or {}).get("paths"), event   # yaml reads `on` as True
    script = (ROOT / "scripts" / "compose_check.sh").read_text()
    for step in ("--wait-timeout", "RestartCount", '"persistent":true', "--force-recreate",
                 "down -v"):
        assert step in script, step


FAKE_DOCKER = r"""#!/bin/bash
case "$*" in
  *" ps -aq"*) [ -n "$FAKE_NO_PS" ] || echo c1 ;;
  inspect*) echo "/c1 running 0" ;;
  *"exec -T api"*) echo '{"status":"ok","persistent":true}' ;;
  *" logs api"*) n=$(cat "$FAKE_DIR/n" 2>/dev/null || echo 0); echo $((n + 1)) > "$FAKE_DIR/n"
    if [ "$n" = 0 ]; then echo "UserWarning: Qdrant/Ollama unavailable"
    elif [ -n "$FAKE_LOGS_FAIL" ]; then exit 1; fi ;;
esac
exit 0
"""


@pytest.mark.parametrize("fault, said", [("FAKE_NO_PS", "no container"),
                                         ("FAKE_LOGS_FAIL", "logs")])
def test_the_compose_check_fails_when_docker_says_nothing(tmp_path, fault, said):
    """Audit: a check that reads nothing passed: no container listed made the restart loop run
    zero times, and the api's logs failing on the second read made a count of 0, "memory on"."""
    (tmp_path / "docker").write_text(FAKE_DOCKER)
    (tmp_path / "docker").chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "FAKE_DIR": str(tmp_path),
           "COMPOSE_CHECK_SETTLE": "0", fault: "1"}
    r = subprocess.run(["bash", str(ROOT / "scripts" / "compose_check.sh")], env=env,
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 1 and said in r.stderr, (r.returncode, r.stderr[-400:])


def test_the_memory_sampler_says_when_its_container_went_away(monkeypatch, capsys):
    """Audit: `docker exec` on a gone container returned empty text, read as 0 MiB until the
    deadline, and the end's memory.events (its oom_kill count) came out {}."""
    import json
    from scripts.live_check import memory_sample as ms
    stats = iter(["anon 104857600\nshmem 0\nkernel 0\nsock 0\nfile_mapped 0\npgmajfault 1\n",
                  "anon 209715200\nshmem 0\nkernel 0\nsock 0\nfile_mapped 0\npgmajfault 3\n"])

    def run(cmd, **kw):
        assert kw.get("check") is True, "a failed docker exec must raise, never read as 0 MiB"
        try:
            return subprocess.CompletedProcess(cmd, 0, stdout=next(stats))
        except StopIteration:
            raise subprocess.CalledProcessError(1, cmd, stderr="No such container") from None
    monkeypatch.setattr(ms.subprocess, "run", run)
    monkeypatch.setattr(ms.time, "sleep", lambda s: None)
    monkeypatch.setattr(sys, "argv", ["memory_sample.py", "c", "--deadline", "60"])
    ms.main()
    out = json.loads(capsys.readouterr().out)
    assert out["held_max_MiB"] == 200 and out["samples"] == 1
    assert "No such container" in out["stopped_early"] and out["events"] is None


def test_a_memory_sampler_lives_once_in_scripts_live_check():
    """1b-3b-2-4 retro: three Parts each copied their own cgroup sampler into docs/proof. Memory is
    sampled by scripts/live_check/memory_sample.py; a proof keeps its output, not a fifth copy."""
    copies = {"docs/proof/1b-3b-2-2/harness/drive.py.txt",
              "docs/proof/1b-3b-2-3b/harness/drive.py.txt", "docs/proof/1b-3b-2-3b/harness/stack.txt",
              "docs/proof/1b-3b-2-4/harness/sample.py.txt"}   # before the one sampler existed

    def code(p):   # a proof's harness, never its prose, its output or a plant list's planted text
        return p.name != "plants.py" and ("harness" in p.parts or p.suffix in (".py", ".sh")
                                          or p.name.endswith((".py.txt", ".sh.txt")))
    readers = {p.relative_to(ROOT).as_posix() for p in (ROOT / "docs" / "proof").rglob("*")
               if p.is_file() and code(p) and "/sys/fs/cgroup" in p.read_text(errors="ignore")}
    assert copies <= readers, "no vacuous pass: the old copies are found"
    assert readers - copies == set(), "sample with scripts/live_check/memory_sample.py"
    assert "memory_sample.py" in (ROOT / "scripts" / "live_check" / "README.md").read_text()


def test_nothing_git_ignores_enters_the_api_image():
    """1b-3b-2-4 retro: `.dockerignore` was a hand-kept copy of `.gitignore` and drifted. A local
    build's `COPY . .` took .live/ (the test databases' data and password files) and .pgdata/
    into the image: 7.8 GB, which filled the Mac. What git ignores is local state, never source."""
    def entries(path):
        return {ln.strip() for ln in path.read_text().splitlines()
                if ln.strip() and not ln.lstrip().startswith(("#", "!"))}

    def as_docker(pat):
        # by meaning (audit): git matches a pattern with no inner slash at any depth, docker only
        # at the context's root, so `*.csv` is `**/*.csv` there. `!` re-includes are skipped:
        # docker excluding more is the safe side. Nested .gitignore files aren't read (frontend/
        # is excluded whole).
        return pat if "/" in pat.rstrip("/") else f"**/{pat}"
    missing = {as_docker(p) for p in entries(ROOT / ".gitignore")} - entries(ROOT / ".dockerignore")
    assert missing == set(), f"git ignores these, the image doesn't: {sorted(missing)}"


def test_the_compose_check_asks_for_disk_first_and_leaves_no_images():
    """1b-3b-2-4 retro: two local runs filled the Mac (colima's disk grows on it and gives back
    only when trimmed), and docker's store failed with I/O errors. The check refuses up front
    when the disk is short, and takes its 1.3 GB images with it when it ends."""
    script = (ROOT / "scripts" / "compose_check.sh").read_text()
    assert "df -Pk" in script and "MIN_FREE_GB" in script, "no free-disk preflight"
    assert "--rmi local" in script, "the check's built images stay behind"
    assert script.index("MIN_FREE_GB") < script.index("dc build"), "the preflight runs after the build"


def test_a_service_past_its_limit_restarts_alone():
    """README: a service past its limit is stopped and restarted alone (test-analyzer 4)."""
    assert {s: v.get("restart") for s, v in _compose()["services"].items()} == \
        dict.fromkeys(_compose()["services"], "unless-stopped")


def test_the_measured_settings_are_the_defaults():
    """Each peak holds for the setting it was measured at: the worker's runs at once (compose's
    default and the code's), Ollama's parallel slots, loaded models and keep-alive."""
    from api.config import Settings
    services = _compose()["services"]
    assert "WORKER_CONCURRENCY=${WORKER_CONCURRENCY:-2}" in services["worker"]["environment"]
    assert Settings.model_fields["worker_concurrency"].default == 2
    assert {"OLLAMA_NUM_PARALLEL=4", "OLLAMA_MAX_LOADED_MODELS=1",
            "OLLAMA_KEEP_ALIVE=-1"} <= set(services["ollama"]["environment"])


def test_every_image_is_pinned_and_the_frontend_is_built_once():
    """A peak is the image's it was measured on: each image by its multi-arch index digest (a
    `latest` tag moved qdrant to a server our client calls incompatible). The frontend is built
    into its image (`next build` needs its devDependencies and ~1.1 GiB; compose's old
    `npm install && npm run build` at start skipped them under NODE_ENV=production and never
    built), so its limit holds `next start` only."""
    import re
    services = _compose()["services"]
    for s, v in services.items():
        if "image" in v:
            assert re.search(r"@sha256:[0-9a-f]{64}$", v["image"]), f"{s}: {v['image']}"
    fe = services["frontend"]
    assert fe["build"]["context"] == "./frontend" and "command" not in fe and "volumes" not in fe
    dockerfile = (ROOT / "frontend" / "Dockerfile").read_text()
    # every FROM pinned, the API's and the worker's image too (test-analyzer 2)
    for path in (ROOT / "Dockerfile", ROOT / "frontend" / "Dockerfile"):
        froms = re.findall(r"^FROM (\S+)", path.read_text(), re.M)
        assert froms and all(re.search(r"@sha256:[0-9a-f]{64}$", f) for f in froms), froms
    assert re.search(r"^RUN npm ci$", dockerfile, re.M)
    assert re.search(r"^RUN npm run build && npm prune --omit=dev$", dockerfile, re.M)
    # the app runs as node, and can write its own cache (code-review 3)
    assert re.search(r"^USER node$", dockerfile, re.M)
    assert re.search(r"^COPY --chown=node:node --from=build /app/\.next \./\.next$", dockerfile,
                     re.M)
    # NEXT_PUBLIC_* are inlined into the browser bundle when it is built: build args, not env,
    # each declared in the Dockerfile (an undeclared one is dropped without a word)
    args = {"NEXT_PUBLIC_API_URL", "NEXT_PUBLIC_SUPABASE_URL", "NEXT_PUBLIC_SUPABASE_ANON_KEY"}
    assert set(fe["build"]["args"]) == args
    assert set(re.findall(r"^ARG (\w+)$", dockerfile, re.M)) == args
    ignored = (ROOT / "frontend" / ".dockerignore").read_text().split()
    assert {"node_modules", ".next", ".env*"} <= set(ignored)   # no local build or secret copied


def test_a_tables_budget_fits_its_refresh_share_and_never_refuses_an_ordinary_table():
    """TABLE_BYTES is a refresh's share over what a table's rows cost once built: the rows, the
    frame built from them, the parquet buffer and its copy waiting for the reader
    (docs/proof/1b-3b-2-3b/ratios.txt), plus what a refresh holds beside its table (its pages in
    flight). And it never refuses an ordinary table: every vendor's largest measured row at
    ROW_CAP with 25 % to spare, and every table measured whole."""
    from api.routes.imports import (FRAME_RATIO, PARQUET_RATIO, REFRESH_OVERHEAD, REFRESH_SHARE,
                                    ROW_BYTES_MAX, TABLE_HELD_MAX)
    from connectors.imports import ROW_CAP, TABLE_BYTES
    assert TABLE_BYTES * (1 + FRAME_RATIO + PARQUET_RATIO) + REFRESH_OVERHEAD <= REFRESH_SHARE
    assert TABLE_BYTES >= 1.25 * ROW_CAP * ROW_BYTES_MAX
    assert TABLE_BYTES >= TABLE_HELD_MAX


def test_a_filesystem_whose_locks_dont_hold_is_said_at_start(monkeypatch, caplog):
    assert cc.lock_holds()
    monkeypatch.setattr(cc.fcntl, "flock", lambda fd, op: None)   # every lock granted (NFS-like)
    assert not cc.lock_holds()
    cc.start_reader()
    assert "may not be gated per host" in caplog.text


def test_a_restart_while_the_other_process_reads_starts(reader_lock, caplog):
    """Review (blocker): the probe took the live lock, so restarting the API while the worker
    read crashed its start with BlockingIOError."""
    fd = os.open(reader_lock, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)   # the other process, mid-read
    try:
        cc.start_reader()
    finally:
        os.close(fd)
    assert "may not be gated" not in caplog.text


def test_the_api_and_the_worker_starting_together_both_start(reader_lock, caplog):
    """Re-review: the other process's probe holding the probe file crashed this one's start."""
    fd = os.open(reader_lock + ".probe", os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)   # the other process, probing at the same moment
    try:
        cc.start_reader()
    finally:
        os.close(fd)
    assert "may not be gated" not in caplog.text


def test_a_lock_path_that_cant_be_opened_stops_the_start_with_its_path(monkeypatch, tmp_path):
    from api.config import settings
    ro = tmp_path / "ro"
    ro.mkdir()
    ro.chmod(0o500)
    try:
        monkeypatch.setattr(settings, "reader_lock_path", str(ro / "reader.lock"))
        with pytest.raises(RuntimeError, match="read lock can't be opened at .*ro/reader.lock"):
            cc.start_reader()
    finally:
        ro.chmod(0o700)


async def test_a_lock_that_cant_be_opened_is_the_servers_503_never_the_files_fault(
        monkeypatch, tmp_path, caplog):
    """Review: a raw OSError was a 500, and chat's switch said "can't be read: start over"."""
    from api.config import settings
    target = tmp_path / "elsewhere"
    target.write_text("")
    (tmp_path / "reader.lock").symlink_to(target)   # planted in the shared volume
    monkeypatch.setattr(settings, "reader_lock_path", str(tmp_path / "reader.lock"))
    cc.reading_for.set(("u1", True))
    with pytest.raises(cc.ReaderBusy):
        await cc.read_untrusted(b"a\n1\n", ".csv")
    assert "read lock can't be opened" in caplog.text


async def test_a_route_that_reads_without_a_signed_in_user_is_refused_loudly(caplog):
    """Review (B2): an API read with no user ran as the background user: unbounded, untimed.
    Now our bug, logged and answered 500 (CredentialScope), never a read."""
    import httpx
    from fastapi import APIRouter

    from orchestrator.runner import in_memory_deps
    from tests.test_workspace_api import _app
    app, router = _app(in_memory_deps()), APIRouter()

    @router.post("/sneaky")   # a plant: another auth dependency, or none
    async def sneaky():
        await cc.read_untrusted(b"a\n1\n", ".csv")
        return {}
    app.include_router(router)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
        r = await client.post("/sneaky")
    assert r.status_code == 500 and "no signed-in user" in caplog.text


async def test_outside_a_request_a_read_is_the_background_users():
    """The worker, the embedded worker's runs, evals and scripts: no request, never refused."""
    assert cc.reading_for.get() is None
    df, _ = await cc.read_untrusted(b"a\n1\n", ".csv")
    assert len(df) == 1


# ── who a read is for ───────────────────────────────────────────────────────────────────────

def test_the_user_is_set_in_an_async_dependency():
    """A sync dependency runs in a copied context: the endpoint wouldn't see the user."""
    from api.auth import get_current_user
    assert inspect.iscoroutinefunction(get_current_user)


async def test_a_signed_in_request_reads_as_its_user(monkeypatch):
    import api.auth as auth
    monkeypatch.setattr(auth, "_decode_token", lambda token: {"sub": "u9"})
    request = SimpleNamespace(state=SimpleNamespace())
    await auth.get_current_user(request, SimpleNamespace(scheme="Bearer", credentials="t"))
    assert cc.reading_for.get() == ("u9", True)


async def test_an_import_refresh_reads_as_its_owner_in_the_background(monkeypatch):
    from api.routes import imports as route
    seen = []

    async def refresh(*a, **k):
        seen.append(cc.reading_for.get())
    monkeypatch.setattr(route.imp, "refresh", refresh)
    cc.reading_for.set(("requester", True))
    rec = SimpleNamespace(user_id="owner", id="i1")

    class Store:   # the claim held throughout: every stamp lands, the row reads back
        async def save_refresh(self, *a, **k):
            return True

        async def get_import(self, *a):
            return rec
    state = SimpleNamespace(session_store=Store())
    route._start(SimpleNamespace(app=SimpleNamespace(state=state)), rec, "tok")
    await asyncio.gather(*state.import_tasks)
    assert seen == [("owner", False)] and cc.reading_for.get() == ("requester", True)
    # a run's read: tests/test_durable_runs.py::test_a_runs_file_read_is_its_users_background_read
