"""P4: during a real read, the OOM killer's view of this (API-like) process and of the reader child
(/proc/<pid>/oom_score_adj and oom_score), read from outside the child. Linux; argv: label.

    docker run --rm --memory 5g -v <checkout>:/src:ro --tmpfs /src/session_data \
      -v <dir holding p4.py and big.csv>:/data:ro aai-linux:<tag> /venv/bin/python /data/p4.py <label>

No --oom-score-adj (scripts/linux_tests.sh sets 1000 on its container): the process starts at 0,
as the API does in compose."""
import asyncio
import os
import signal
import sys
import threading
import time
from pathlib import Path


def procs():
    out = {}
    for d in Path("/proc").iterdir():
        if d.name.isdigit():
            try:
                stat = (d / "stat").read_text()
                ppid = int(stat.rsplit(")", 1)[1].split()[1])
                out[int(d.name)] = (ppid, (d / "oom_score_adj").read_text().strip(),
                                    (d / "oom_score").read_text().strip())
            except OSError:
                pass
    return out


def main():
    signal.alarm(200)
    sys.path.insert(0, "/src")
    os.environ.setdefault("ENCRYPTION_KEY", "x")
    from connectors.csv_connector import read_untrusted
    content = Path("/data/big.csv").read_bytes()
    me, seen, done = os.getpid(), {}, threading.Event()

    def watch():
        while not done.is_set():
            ps = procs()
            for pid, (ppid, adj, score) in ps.items():
                # a grandchild of this process: the forkserver's child, the one reading
                if ppid != me and ps.get(ppid, (None,))[0] == me:
                    seen.setdefault("child", (pid, adj, score))
                    seen["child"] = (pid, adj, max(score, seen["child"][2], key=int))
            seen["api"] = (me, *ps[me][1:])
            time.sleep(0.02)

    t = threading.Thread(target=watch, daemon=True)
    t.start()
    asyncio.run(read_untrusted(content, ".csv"))
    done.set()
    t.join()
    for k in ("api", "child"):
        pid, adj, score = seen.get(k, (None, "-", "-"))
        print(f"[{sys.argv[1]}] {k:5} pid {pid}: oom_score_adj {adj}, oom_score {score}")


if __name__ == "__main__":
    main()
