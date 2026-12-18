"""1b-3c live proof, P1-P3, against a stack up.sh started in CHECKOUT (main or the branch).

    uv run python proof.py <checkout> <label>      # prints the lines the proof README quotes
P1 client left: the host lock held by another process, an upload by curl --max-time 5; the lock
   released; did the abandoned upload get stored (main) or dropped, logged (branch)?
P2b, P2 the API's peak RSS (ps every 50 ms) during an upload of 23M one-digit ints, then of a 95 MB
   CSV. A frame unpickled and dropped within tens of ms falls between samples: shape_peak.py is
   the measure of I4; these show the request's whole peak.
P3 a run whose read waits on the held lock: the worker's RSS over 20 s, then the run cancelled.
$0: ANTHROPIC_API_KEY is a dummy in the stack's env, and every run is cancelled before intake."""
import fcntl
import hashlib
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx

sys.path.insert(0, sys.argv[1])
from scripts.live_check.session_token import token  # noqa: E402

CHECKOUT, LABEL = Path(sys.argv[1]), sys.argv[2]
API, H = "http://127.0.0.1:8000", {"Authorization": f"Bearer {token()}"}
SCRATCH = Path(os.environ.get("PROOF_SCRATCH", Path(__file__).parent))
BIG, SMALL = SCRATCH / "big.csv", SCRATCH / "small.csv"


def corpus():
    """Fresh bytes every run: the upload route answers bytes the user already has from the store,
    never reading them (and main and the branch share one Postgres)."""
    base = SCRATCH / "big-base.csv"
    if not base.exists():
        with base.open("w") as f:
            f.write("id,region,product,amount,note\n")
            i = 0
            while f.tell() < 95 * 2**20:
                f.write(f"{i},r{i % 50},p{i % 977},{i * 7 % 100000 / 100},note number {i % 31337}\n")
                i += 1
    nonce = time.time_ns()
    shutil.copy(base, BIG)
    with BIG.open("a") as f:
        f.write(f"{nonce},r0,p0,0,nonce\n")
    SMALL.write_text(f"a,b\n1,2\n{nonce},4\n")


def pids():
    worker_uv, api_uv = [int(x) for x in (CHECKOUT / ".live/pids").read_text().split()[:2]]
    child = lambda p: int(subprocess.run(["pgrep", "-P", str(p)], capture_output=True,  # noqa: E731
                                         text=True).stdout.split()[0])
    return child(worker_uv), child(api_uv)


def rss_mib(pid):
    return int(subprocess.run(["ps", "-o", "rss=", "-p", str(pid)], capture_output=True,
                              text=True).stdout.strip() or 0) / 1024


class Sampler(threading.Thread):
    def __init__(self, pid):
        super().__init__(daemon=True)
        self.pid, self.peak, self.go = pid, 0.0, True

    def run(self):
        while self.go:
            self.peak = max(self.peak, rss_mib(self.pid))
            time.sleep(0.05)


class Lock:
    """The host's read lock held as another process would hold it mid-read."""
    def __enter__(self):
        self.f = open(CHECKOUT / "session_data/reader.lock", "a+")
        fcntl.flock(self.f, fcntl.LOCK_EX)
        return self

    def __exit__(self, *a):
        fcntl.flock(self.f, fcntl.LOCK_UN)
        self.f.close()


def stored(c, path):
    """Whether any stored version holds these exact bytes (a same-name upload is a new version
    of its dataset, so counting datasets says nothing)."""
    h = hashlib.sha256(path.read_bytes()).hexdigest()
    return any(v["content_hash"] == h for d in c.get(f"{API}/api/datasets", headers=H)
               .raise_for_status().json() for v in d["versions"])


def upload_peak(c, api, path):
    base = rss_mib(api)
    s = Sampler(api)
    s.start()
    t = time.monotonic()
    with path.open("rb") as f:
        up = c.post(f"{API}/connectors/upload", headers=H, files={"file": f})
    s.go = False
    s.join()
    return up, (f"{up.status_code} in {time.monotonic() - t:.1f} s; API RSS before {base:.0f} MiB, "
                f"peak {s.peak:.0f} MiB (+{s.peak - base:.0f})")


def main():
    corpus()
    worker, api = pids()
    log = CHECKOUT / ".live/api.log"
    with httpx.Client(timeout=300) as c:
        # P2b: a file whose frame is ~4x its bytes (one-digit ints, int64 each)
        ints = SCRATCH / "ints.csv"
        with ints.open("w") as f:
            f.write("a,b,c,d,e,f,g,h,i,j\n")
            row = "1,2,3,4,5,6,7,8,9,0\n" * 1000
            for _ in range(2300):   # 23M cells, under the reader's 25M
                f.write(row)
            f.write(f"{time.time_ns() % 10},0,0,0,0,0,0,0,0,{time.time_ns()}\n")
        _, said = upload_peak(c, api, ints)
        print(f"[{LABEL}] P2b upload of {ints.stat().st_size / 2**20:.0f} MiB of one-digit ints "
              f"(23M cells): {said}")

        # P2, the lock free
        up, said = upload_peak(c, api, BIG)
        print(f"[{LABEL}] P2 upload of {BIG.stat().st_size / 2**20:.0f} MiB: {said}")
        version = up.json()["dataset_version_id"]

        # P1
        log_at = log.stat().st_size
        with Lock():
            t = time.monotonic()
            r = subprocess.run(["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}", "--max-time", "5",
                                "-H", f"Authorization: Bearer {token()}", "-F", f"file=@{SMALL}",
                                f"{API}/connectors/upload"], capture_output=True, text=True)
            print(f"[{LABEL}] P1 curl gave up after {time.monotonic() - t:.1f} s (code {r.stdout})")
            time.sleep(3)
            said = log.read_bytes()[log_at:].decode(errors="replace")
            print(f"[{LABEL}] P1 api.log while the lock is still held: "
                  f"{[ln for ln in said.splitlines() if 'caller left' in ln] or 'no caller-left line'}")
        time.sleep(5)   # the lock released: a waiting read takes its turn now
        print(f"[{LABEL}] P1 sha256 {hashlib.sha256(SMALL.read_bytes()).hexdigest()[:12]} stored "
              f"5 s after the lock's release: {stored(c, SMALL)}")

        # P3
        with Lock():
            run = c.post(f"{API}/chat", headers=H, json={"message": "Give me an overview.",
                                                         "dataset_version_id": version})
            run_id = run.raise_for_status().json()["run_id"]
            base = rss_mib(worker)
            samples = []
            for _ in range(40):
                samples.append(rss_mib(worker))
                time.sleep(0.5)
            print(f"[{LABEL}] P3 worker RSS while its read waits 20 s: start {base:.0f} MiB, "
                  f"max {max(samples):.0f}, last {samples[-1]:.0f} MiB")
            c.post(f"{API}/runs/{run_id}/cancel", headers=H).raise_for_status()
        time.sleep(5)
        print(f"[{LABEL}] P3 run {run_id}: {c.get(f'{API}/runs/{run_id}', headers=H).json().get('status')}")


main()
