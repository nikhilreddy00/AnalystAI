"""A container's cgroup v2 memory, sampled every 0.25 s until --until's file exists or --deadline.

The one sampler for sizing a limit (1b-3b-2-2, -2-3b and -2-4 each copied their own into
docs/proof). held = anon + shmem + kernel + sock: page cache is reclaimed before an OOM kill, so
it isn't counted; file_mapped (mmapped files: a model, segments) is added for a service whose
working set is mapped, since a limit below it thrashes instead of killing. Prints, as one JSON
line: the maxima, what they were made of, memory.peak, the pgmajfault delta and memory.events.
Kernel 6.8 can't reset memory.peak: give each scenario a fresh container.

    uv run python scripts/live_check/memory_sample.py <container> [--until FILE] [--deadline S]
"""
import argparse
import json
import os
import subprocess
import time

MiB = 2**20
HELD = ("anon", "shmem", "kernel", "sock")


def read(container: str, name: str) -> str:
    # check=True: a gone container's empty answer would read as 0 MiB (1b-3b-2-4 retro audit)
    return subprocess.run(["docker", "exec", container, "cat", f"/sys/fs/cgroup/{name}"],
                          capture_output=True, text=True, timeout=10, check=True).stdout


def stat(container: str) -> dict[str, int]:
    return {k: int(v) for k, v in (ln.split() for ln in read(container, "memory.stat").splitlines())}


def main() -> None:
    p = argparse.ArgumentParser(description="a container's cgroup v2 memory, sampled")
    p.add_argument("container")
    p.add_argument("--until", help="stop once this file exists (the load script touches it)")
    p.add_argument("--deadline", type=float, default=1800, help="seconds, at most")
    a = p.parse_args()
    s0 = stat(a.container)
    t0 = time.time()
    best = {"held": 0, "held_fm": 0, "file_mapped": 0}
    at: dict[str, dict[str, int]] = {}
    n, stopped = 0, None
    while time.time() - t0 < a.deadline and not (a.until and os.path.exists(a.until)):
        try:
            s = stat(a.container)
        except subprocess.CalledProcessError as e:   # the container went away (an OOM kill?)
            stopped = f"docker exec failed: {(e.stderr or '').strip() or e.returncode}"
            break
        held = sum(s.get(k, 0) for k in HELD)
        fm = s.get("file_mapped", 0)
        for k, v in (("held", held), ("held_fm", held + fm), ("file_mapped", fm)):
            if v > best[k]:
                best[k] = v
                at[k] = {x: round(s.get(x, 0) / MiB) for x in (*HELD, "file_mapped", "file")}
        n += 1
        time.sleep(0.25)
    end: dict = {"memory_peak_MiB": None, "pgmajfault_delta": None, "events": None}
    if stopped is None:   # a gone container has no end to read: null, never 0
        s1 = stat(a.container)
        end = {"memory_peak_MiB": round(int(read(a.container, "memory.peak").strip() or 0) / MiB),
               "pgmajfault_delta": s1.get("pgmajfault", 0) - s0.get("pgmajfault", 0),
               "events": {k: int(v) for k, v in (ln.split() for ln in
                                                 read(a.container, "memory.events").splitlines())}}
    print(json.dumps({
        "container": a.container, "samples": n, "seconds": round(time.time() - t0),
        "stopped_early": stopped,
        "held_max_MiB": round(best["held"] / MiB),
        "held_plus_file_mapped_max_MiB": round(best["held_fm"] / MiB),
        "file_mapped_max_MiB": round(best["file_mapped"] / MiB),
        "at_held_max": at.get("held"), "at_held_fm_max": at.get("held_fm"), **end}))


if __name__ == "__main__":
    main()
