"""1b-3d-2 live proof, against a stack scripts/live_check/up.sh started in CHECKOUT.

    uv run python proof.py <checkout> <label> <worker lock file> [n]   # K1: an upload's wall time
    uv run python proof.py <checkout> <label> --gone-root                # a run whose root is gone

K1: a run's ingestion reads the 95 MiB CSV in the worker; the moment the worker holds its reader
lock (polled with flock LOCK_NB, released at once), a 3-row upload is timed. A = up.sh's default
(both processes on session_data/reader.lock); B = each its own (WORKER_/API_READER_LOCK).
Fresh bytes every upload (the route answers bytes already stored without reading them). Each run
is cancelled after the measure; the checkout has no .env: dummy model keys, $0."""
import fcntl
import shutil
import sys
import time
from pathlib import Path

import httpx

CHECKOUT, LABEL = Path(sys.argv[1]), sys.argv[2]
sys.path.insert(0, str(CHECKOUT))
from scripts.live_check.session_token import token  # noqa: E402

API, H = "http://127.0.0.1:8000", {"Authorization": f"Bearer {token()}"}
SCRATCH = Path(__file__).parent
BASE = SCRATCH / "big-base.csv"


def fresh(name: str, big: bool) -> Path:
    if big and not BASE.exists():
        with BASE.open("w") as f:
            f.write("id,region,product,amount,note\n")
            i = 0
            while f.tell() < 95 * 2**20:
                f.write(f"{i},r{i % 50},p{i % 977},{i * 7 % 100000 / 100},note number {i % 31337}\n")
                i += 1
    p = SCRATCH / name
    if big:
        shutil.copy(BASE, p)
        with p.open("a") as f:
            f.write(f"{time.time_ns()},r0,p0,0,nonce\n")
    else:
        p.write_text(f"a,b\n1,2\n{time.time_ns()},4\n")
    return p


def upload(c, path: Path):
    t = time.monotonic()
    with path.open("rb") as f:
        r = c.post(f"{API}/connectors/upload", headers=H, files={"file": (path.name, f, "text/csv")})
    return r, time.monotonic() - t


def held(lock: Path, limit: float = 60) -> float:
    """Seconds until another process holds the lock (polled every 10 ms)."""
    t = time.monotonic()
    while time.monotonic() - t < limit:
        if lock.exists():
            with lock.open("a+") as f:
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    fcntl.flock(f, fcntl.LOCK_UN)
                except BlockingIOError:
                    return time.monotonic() - t
        time.sleep(0.01)
    raise SystemExit(f"[{LABEL}] the worker never held {lock} in {limit} s")


def run(c, version: str) -> str:
    r = c.post(f"{API}/chat", headers=H, json={"message": "Give me an overview.",
                                               "dataset_version_id": version})
    return r.raise_for_status().json()["run_id"]


def ended(c, run_id: str) -> str:
    c.post(f"{API}/runs/{run_id}/cancel", headers=H)
    for _ in range(60):
        status = c.get(f"{API}/runs/{run_id}", headers=H).json().get("status")
        if status not in ("queued", "running"):
            return status
        time.sleep(0.5)
    return status


def k1(lock: Path, n: int) -> None:
    with httpx.Client(timeout=300) as c:
        for i in range(n + 1):   # the first is the warm-up (a cold worker loads its libraries)
            big, took = upload(c, fresh("big.csv", True))
            version = big.raise_for_status().json()["dataset_version_id"]
            run_id = run(c, version)
            wait = held(lock)
            small, secs = upload(c, fresh("small.csv", False))
            status = ended(c, run_id)
            tag = "warm-up" if i == 0 else f"#{i}"
            print(f"[{LABEL}] {tag}: big upload {big.status_code} in {took:.1f} s; worker held the "
                  f"lock {wait:.2f} s after the run began; 3-row upload {small.status_code} in "
                  f"{secs:.2f} s; run {status}", flush=True)
            time.sleep(2)


def gone_root() -> None:
    log = CHECKOUT / ".live/worker.log"
    with httpx.Client(timeout=300) as c:
        up, _ = upload(c, fresh("small.csv", False))
        version = up.raise_for_status().json()["dataset_version_id"]
        root = CHECKOUT / "uploads"
        shutil.rmtree(root)
        at = log.stat().st_size
        run_id = run(c, version)
        for _ in range(60):
            got = c.get(f"{API}/runs/{run_id}", headers=H).json()
            if got.get("status") not in ("queued", "running"):
                break
            time.sleep(0.5)
        said = log.read_bytes()[at:].decode(errors="replace").splitlines()
        print(f"[{LABEL}] gone root: run {got.get('status')}: {got.get('error') or got.get('error_message')!r}")
        print(f"[{LABEL}] gone root: worker.log ERROR lines: "
              f"{[ln[:200] for ln in said if 'ERROR' in ln]}")
        print(f"[{LABEL}] gone root: 'missing upload' in the log: "
              f"{any('missing upload' in ln for ln in said)}")


if sys.argv[3] == "--gone-root":
    gone_root()
else:
    k1(Path(sys.argv[3]), int(sys.argv[4]) if len(sys.argv) > 4 else 2)
