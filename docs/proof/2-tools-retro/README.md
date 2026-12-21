# Part 2-tools retro: proof

Three recurrences, each fixed at the reason the last fix didn't hold (`docs/baselines/phase5_8c.md`,
"Part 2-tools retro").

| Row | Fix | Proof |
|---|---|---|
| P58-125 | `scripts/linux_tests.sh` keys its image by `uv.lock` and the recipe | red.txt (red on main), plants.txt r1; image b8c7c51c8de8 holds main's uv.lock (both 9f7cee600da4), tagged `aai-linux:b9d48aae2c3a` |
| P58-32 | `scripts/hooks/no_piped_test_commit.sh` refuses a piped push and a piped gate before a commit or push | red.txt (6 rows red on main), plants.txt r2a–r2h, a1, a2 |
| D1-59 | `scripts/hooks/turn_clock.sh` gives every turn the machine's clock and the wall-clock line | red.txt, plants.txt r3a–r3d, clock.txt (live, on a turn the user didn't type) |

Plants: 13 of 13 caught (plants.txt, at 5a23eed5, after the review's fixes); 14 of 14 at 57a91b21
with the pre-push line-cap plant (after CI's red); 16 of 16 at 3a804ebe with the post-green
audit's two (a1, a2).

## Tests changed

New tests, not listed here, are named in the table and red.txt: the image-key test with its
`_image_key` helper, 27 rows added to `test_a_piped_test_run_never_commits` (18 deny, 9 allow:
10 at first, 12 from the review, 5 from the post-green audit; every earlier row kept), and the
clock test (five rows, one running the real ledger).

- `tests/test_push_checks.py::<module>` (module changed): `TREE_GUARDS` adds `tests/test_steering_size.py`, so the pre-push test now also requires the line-cap test in the hook's always-run list (CI's red on PR #68: no test names CODING_STANDARDS.md, so the touched pick never ran its cap). Nothing it checked before is dropped.
- `tests/test_shell_edit_hook.py::<module>` (module changed): imports `os` and `re`, and names `CLOCK`.

No test was weakened or deleted.
