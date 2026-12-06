#!/usr/bin/env bash
# The Linux-only tests (RLIMITs, VmHWM across exec, Arrow's exit abort) in a Linux container under
# colima, before CI sees them (retro 6c-fixes-1a, P58-84: that behaviour was first seen in CI each
# time; a test image was built by hand twice, with no recipe).
#   scripts/linux_tests.sh [test files]      # default: scripts/push_checks.py linux-tests
# Not CI: colima is aarch64, CI x86_64, and one serial run won't show a timing abort (P58-59).
# Exit 3: colima isn't up or its VM is under 8 GiB (the hook warns; PREPUSH_LINUX=1 stops).
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"

# P58-83: a memory probe beside SQL Server in colima's 6 GiB VM got SQL Server OOM-killed. The test
# container is capped at 5 GiB (measured peak 3.9 GiB, page cache included) and is the kernel's
# first choice (--oom-score-adj 1000): past the VM's room it dies, never SQL Server; the VM needs
# 8 GiB for it beside both test databases (`--memory` applies only when colima creates the VM)
mem=$(colima list --json 2>/dev/null | python3 -c 'import json,sys
print(next((json.loads(l)["memory"] for l in sys.stdin if json.loads(l).get("status") == "Running"), 0))' || echo 0)
if [ "$mem" -lt $((8 * 1024 ** 3)) ]; then
  echo "linux_tests: colima isn't running with 8 GiB (has $((mem / 1024 ** 3)) GiB):" \
    "colima stop && colima start --memory 8 (scripts/test_dbs.sh up starts it so)"
  exit 3
fi

# The image holds only the dependencies. libodbc2: pyodbc's wheel loads it (a test builds an
# mssql+pyodbc engine); no SQL Server driver. UV_PROJECT_ENVIRONMENT: the venv lives outside /src,
# where the repo's files are copied at run time.
dockerfile='FROM ghcr.io/astral-sh/uv:python3.11-bookworm-slim
RUN apt-get update -q && apt-get install -yq --no-install-recommends libodbc2 && rm -rf /var/lib/apt/lists/*
ENV UV_PROJECT_ENVIRONMENT=/venv PYTHONDONTWRITEBYTECODE=1
WORKDIR /src
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --extra dev --no-install-project'
# tagged by what decides it (never stale); the one before is removed (they are 1.3 GB each)
h=$( (cat pyproject.toml uv.lock; printf '%s' "$dockerfile") | shasum | cut -c1-12)
if ! docker image inspect "aai-linux:$h" >/dev/null 2>&1; then
  ctx=$(mktemp -d)   # the dependency files only: .live/ (the test databases) isn't in .dockerignore
  cp pyproject.toml uv.lock "$ctx"
  printf '%s\n' "$dockerfile" | docker build -q -t "aai-linux:$h" -f - "$ctx" >/dev/null
  rm -rf "$ctx"
  docker image ls aai-linux --format '{{.Tag}}' | grep -vx "$h" | while read -r old; do
    docker rmi "aai-linux:$old" >/dev/null; done
fi
tag="aai-linux:$h"

files=("$@")
[ ${#files[@]} -gt 0 ] || read -ra files <<< "$(uv run python scripts/push_checks.py linux-tests)"
# The repo's files (tracked and new, not ignored) are copied in, never mounted: the upload routes
# write under uploads/ (a read-only mount failed 9 tests), and nothing the run writes reaches the
# checkout. No host environment reaches docker: no TEST_* database (those tests skip), CI_SHARD or seed
code=0
git ls-files -z -co --exclude-standard | while IFS= read -r -d '' f; do
  [ -e "$f" ] && printf '%s\0' "$f"; done |   # a deleted file not yet committed isn't sent
  COPYFILE_DISABLE=1 tar -c --no-mac-metadata --no-xattrs --null -T - |   # no ._* files: one read as an eval case
  docker run -i --rm --memory 5g --memory-swap 5g --oom-score-adj 1000 \
  "$tag" sh -c 'tar -x -C /src && /venv/bin/python -m pytest -q -p no:cacheprovider -rf "$@"; c=$?
    echo "linux_tests: container peak $(($(cat /sys/fs/cgroup/memory.peak) / 1048576)) MB"; exit $c' \
  sh "${files[@]}" || code=$?
if [ "$code" = 137 ]; then
  echo "linux_tests: the test container was killed for memory (its 5 GiB cap, or the VM's room)"
fi
exit "$code"
