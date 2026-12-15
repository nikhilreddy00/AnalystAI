#!/bin/sh
# In the Linux test image: turn the copied files into a checkout as CI's is (full history,
# `fetch-depth: 0`). scripts/linux_tests.sh sends the files and `.linux-history.bundle` (every ref
# and HEAD); this makes DIR/.git from it, HEAD at the bundle's HEAD, the index at HEAD, so the copied
# files read as the working tree (an uncommitted change shows as one). Retro 1b-3b-2-3b (P58-81, 4th:
# a git-reading test failed only in the image, which had no .git).
#   sh scripts/linux_checkout.sh DIR
set -eu
dir=$1
bundle="$dir/.linux-history.bundle"
tmp=$(mktemp -d)
git clone -q --no-checkout "$bundle" "$tmp/r"
mv "$tmp/r/.git" "$dir/.git"
rm -rf "$tmp" "$bundle"
git -C "$dir" reset -q   # the index at HEAD; the files on disk stay as copied
