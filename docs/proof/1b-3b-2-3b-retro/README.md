# 1b-3b-2-3b retro: proof (2026-12-15, branch `5.8c-1b-3b-2-3b-retro`, the Mac + colima, $0)

The retro's fixes, in priority order, then the four reviewers' round. Each new test was red at
its test commit: [red.txt](red.txt). There are 11 plants, each caught for the reason it names:
[plants.txt](plants.txt).

1. **The Linux image runs its tests in a checkout with CI's history** (P58-81, 4th). Before, the
   image got the files without `.git`, so a git-reading test failed only there. Now
   `scripts/linux_tests.sh` sends a bundle of HEAD and `refs/remotes/origin/*`: GitHub's branches
   as last fetched, which is what CI's checkout holds, and never a local branch, stash or note.
   `scripts/linux_checkout.sh` makes `/src/.git` from it, with HEAD detached and the copied files
   as the working tree. A failure of the files' archive now ends the run red. The tests that read
   git run in the image as they do in CI: [linux.txt](linux.txt) (before: 1 failed, 120 skipped;
   after: 537 passed, 117 skipped).
2. **A branch must tick its own handoff entry before it merges** (P58-115). `push_checks.py
   evidence` runs as the hook's first step and as CI's evidence step. It reads the branch
   `<phase>-<id>` against its own phase's handoff (`phase5_8c.md` for 5.8c), matching whole ids;
   the entry's bold may go on in words. CI, the merge gate, stops on an open entry. The hook warns
   and lets a push of unfinished work through, because a block there would push people to a
   false tick or `--no-verify` (code review). It isn't in the GATED `scripts/evidence.py`:
   `check()` is unchanged, so no mutation record is needed. This branch also carries
   1b-3b-2-3b's own tick, held back as a local commit when PR #60 merged without it.
3. **CI's duration claim:** CLAUDE.md and the hook said "4 shards, ~8 min". Shards take 13–30 min
   each, and a 29-minute shard was read as a hang.

Not changed, and why:
- **The evidence gate's lines met by trial:** the gate is already the hook's first step and takes
  under a second, and it prints the line to paste. The reader guard caught its case in the hook's
  2-minute step, as built.
- **Wall clock refresh churn:** `test_wall_clock` accepts any commit of the branch, so one refresh
  before the push is enough. The tool lives in the GATED `scripts/ledger.py`, so this is brief
  wording.
- **Exit 90 (colima not at 8 GiB) stays a warning:** CI's backend jobs are Linux with full history,
  and with the image now matching them, CI is a true first Linux run when colima is down.

CI's first run (PR #61) was red on one shard: the checkout test runs the Mac-side
`linux_tests.sh`, and CI's GNU tar refuses its bsdtar flag (`tar: unrecognized option
'--no-mac-metadata'`). The archive-failure test passed there only because of that error. Both now
need bsdtar: on the Mac, 70 passed; in the Linux image (GNU tar, as CI), 68 passed and the two
skipped with "linux_tests.sh runs on the Mac's bsdtar".

## Tests changed

- `tests/test_push_checks.py::<module>` (module changed): additions only. `import re` (the checkout test reads the container's command), and the `HANDOFF` and `P` constants for the new tests. No existing test or helper is changed.
