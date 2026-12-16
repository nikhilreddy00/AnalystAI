#!/bin/sh
# In the Linux test image: turn the copied files into a checkout as CI's is (full history,
# `fetch-depth: 0`). scripts/linux_tests.sh sends the files and `.linux-history.bundle`: HEAD and
# the host's refs/remotes/origin/* (GitHub's branches as last fetched, what CI's checkout fetches;
# never a local branch, stash or note). This makes DIR/.git from it: origin/* as sent, HEAD detached
# at the sent HEAD, the index at HEAD, so the copied files read as the working tree (an uncommitted
# change shows as one). Retro 1b-3b-2-3b (P58-81, 4th: a git-reading test failed only in the image,
# which had no .git).
#   sh scripts/linux_checkout.sh DIR
set -eu
dir=$1
bundle="$dir/.linux-history.bundle"
git -C "$dir" init -q
git -C "$dir" fetch -q "$bundle" '+refs/remotes/origin/*:refs/remotes/origin/*'
head=$(git bundle list-heads "$bundle" HEAD | cut -d' ' -f1)
git -C "$dir" fetch -q "$bundle" HEAD
git -C "$dir" update-ref --no-deref HEAD "$head"
rm -f "$bundle"
git -C "$dir" reset -q   # the index at HEAD; the files on disk stay as copied
