"""P2c, I4's measure: the peak memory `_shape` adds to the API process, by the kernel's own count
(ru_maxrss, bytes on macOS), in a fresh process per checkout and file. argv: checkout, file.
The `__main__` guard matters: the reader's forkserver child imports `__main__`, and without it the
child re-runs this script and waits on the host lock its parent holds."""
import asyncio
import os
import resource
import signal
import sys


def main():
    signal.alarm(150)
    sys.path.insert(0, sys.argv[1])
    os.chdir(sys.argv[1])
    os.environ.setdefault("ENCRYPTION_KEY", "x")
    from api.routes.connectors import _shape
    content = open(sys.argv[2], "rb").read()
    before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    cols, rows = asyncio.run(_shape(content, ".csv"))
    after = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    print(f"{os.path.basename(sys.argv[1])}: {os.path.getsize(sys.argv[2]) / 2**20:.0f} MiB file, "
          f"{rows} rows x {len(cols)} cols; API peak before _shape {before / 2**20:.0f} MiB, after "
          f"{after / 2**20:.0f} MiB (+{(after - before) / 2**20:.0f})")


if __name__ == "__main__":
    main()
