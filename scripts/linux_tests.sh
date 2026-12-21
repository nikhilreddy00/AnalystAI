#!/usr/bin/env bash
# The Linux-only tests (RLIMITs, VmHWM across exec, Arrow's exit abort) in a Linux container under
# colima, before CI sees them (retro 6c-fixes-1a, P58-84: that behaviour was first seen in CI each
# time; a test image was built by hand twice, with no recipe).
#   scripts/linux_tests.sh [test files]      # default: scripts/push_checks.py linux-tests
# Not CI: colima is aarch64, CI x86_64, and one serial run won't show a timing abort (P58-59).
# Exit 90: colima isn't up or its VM is under 8 GiB (the hook warns; PREPUSH_LINUX=1 stops). Never
# pytest's own codes (its 3 is an INTERNALERROR: review); any other exit is a red run.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"

# P58-83: a memory probe beside SQL Server in colima's 6 GiB VM got SQL Server OOM-killed. The test
# container is capped at 5 GiB (measured peak 3.9 GiB, page cache included) and is the kernel's
# first choice (--oom-score-adj 1000): past the VM's room it dies, never SQL Server; the VM needs
# 8 GiB for it beside both test databases (`--memory` applies only when colima creates the VM)
# (no colima, an error or JSON it can't read: 0, so "not ready", never a comparison that fails open)
mem=$(colima list --json 2>/dev/null | python3 -c 'import json,sys
print(next((json.loads(l)["memory"] for l in sys.stdin if json.loads(l).get("status") == "Running"), 0))' \
  2>/dev/null) || mem=0
[[ "$mem" =~ ^[0-9]+$ ]] || mem=0
if [ "$mem" -lt $((8 * 1024 ** 3)) ]; then
  echo "linux_tests: colima isn't running with 8 GiB (has $((mem / 1024 ** 3)) GiB):" \
    "colima stop && colima start --memory 8 (scripts/test_dbs.sh up starts it so)"
  exit 90
fi

# The image holds only the dependencies. libodbc2: pyodbc's wheel loads it (a test builds an
# mssql+pyodbc engine); no SQL Server driver. git: as CI's runners, for the tests that build a
# repo in tmp_path (P58-109: six failed here, unseen 3 weeks). UV_PROJECT_ENVIRONMENT: the venv
# lives outside /src, where the repo's files are copied at run time. The sync: 5 tries, 4 downloads
# at once (1b-3c: colima's resolver dropped lookups mid-sync three times running; one lookup passed).
dockerfile='FROM ghcr.io/astral-sh/uv:python3.11-bookworm-slim
RUN apt-get update -q && apt-get install -yq --no-install-recommends libodbc2 git && rm -rf /var/lib/apt/lists/*
ENV UV_PROJECT_ENVIRONMENT=/venv PYTHONDONTWRITEBYTECODE=1
WORKDIR /src
COPY pyproject.toml uv.lock ./
RUN for try in 1 2 3 4 5; do UV_CONCURRENT_DOWNLOADS=4 uv sync --frozen --extra dev --no-install-project && exit 0; echo "uv sync failed (try $try of 5)"; sleep 15; done; exit 1'
# tagged by what decides it (never stale); the one before is removed (they are 1.3 GB each).
# `uv sync --frozen` installs only what uv.lock lists, so the key is the lock and the recipe:
# a pyproject.toml edit outside the dependencies rebuilds nothing (retro 2-tools, P58-125: a
# [tool.mutmut] edit rebuilt it, and the sync failed on DNS 5 of 5). ponytail: a [tool.uv] setting
# that changes how uv installs (none today) belongs in the recipe, or it won't re-key the image
h=$( (cat uv.lock; printf '%s' "$dockerfile") | shasum | cut -c1-12)
if ! docker image inspect "aai-linux:$h" >/dev/null 2>&1; then
  ctx=$(mktemp -d)   # the dependency files only: .live/ (the test databases) isn't in .dockerignore
  cp pyproject.toml uv.lock "$ctx"
  printf '%s\n' "$dockerfile" | docker build -q -t "aai-linux:$h" -f - "$ctx" >/dev/null
  rm -rf "$ctx"
  # (`|| true`: grep finds none on a first build, and pipefail ended the run there: review)
  docker image ls aai-linux --format '{{.Tag}}' | { grep -vx "$h" || true; } | while read -r old; do
    docker rmi "aai-linux:$old" >/dev/null; done
fi
tag="aai-linux:$h"

files=("$@")
if [ $# = 0 ]; then
  list=$(uv run python scripts/push_checks.py linux-tests)   # a failure stops here (set -e)
  read -ra files <<< "$list"
fi
[ ${#files[@]} -gt 0 ] || { echo "linux_tests: no Linux-only test files found"; exit 1; }
# The repo's files (tracked and new, not ignored) are copied in, never mounted: the upload routes
# write under uploads/ (a read-only mount failed 9 tests), and nothing the run writes reaches the
# checkout. No host environment reaches docker: no TEST_* database (those tests skip), CI_SHARD or seed.
# Then the history as a bundle (a second archive: `tar -xi` reads both), made a checkout there by
# scripts/linux_checkout.sh: CI checks out full history, so a test reading git runs here as in CI
# (retro 1b-3b-2-3b, P58-81 4th: the files alone, a plant's `git worktree add` failed only here)
code=0
hist=$(mktemp -d)
trap 'rm -rf "$hist"' EXIT
# HEAD and GitHub's branches as last fetched (CI's checkout), never a local branch, stash or note
git bundle create -q "$hist/.linux-history.bundle" HEAD --remotes=origin
{ git ls-files -z -co --exclude-standard | while IFS= read -r -d '' f; do
    if [ -e "$f" ]; then printf '%s\0' "$f"; fi; done |   # a deleted, uncommitted file isn't sent
    COPYFILE_DISABLE=1 tar -c --no-mac-metadata --no-xattrs --null -T - ||   # no ._* files: one read as an eval case
    exit 1   # the first archive's failure, never lost to the group's last status (review)
  COPYFILE_DISABLE=1 tar -c --no-mac-metadata --no-xattrs -C "$hist" .linux-history.bundle; } |
  docker run -i --rm --memory 5g --memory-swap 5g --oom-score-adj 1000 \
  "$tag" sh -c 'tar -xi -C /src && sh /src/scripts/linux_checkout.sh /src &&
    /venv/bin/python -m pytest -q -p no:cacheprovider -rfs "$@"; c=$?
    peak=$(cat /sys/fs/cgroup/memory.peak 2>/dev/null || echo 0)
    echo "linux_tests: container peak $((peak / 1048576)) MB"; exit $c' \
  sh "${files[@]}" || code=$?
if [ "$code" = 137 ]; then
  echo "linux_tests: the test container was killed for memory (its 5 GiB cap, or the VM's room)"
fi
exit "$code"
