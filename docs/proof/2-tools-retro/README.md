# Part 2-tools retro: proof

Three recurrences, each fixed at the reason the last fix didn't hold (`docs/baselines/phase5_8c.md`,
"Part 2-tools retro").

| Row | Fix | Proof |
|---|---|---|
| P58-125 | `scripts/linux_tests.sh` keys its image by `uv.lock` and the recipe | red.txt (red on main), plants.txt r1; image b8c7c51c8de8 holds main's uv.lock (both 9f7cee600da4), tagged `aai-linux:b9d48aae2c3a` |
| P58-32 | `scripts/hooks/no_piped_test_commit.sh` refuses a piped push and a piped gate before a commit or push | red.txt (6 rows red on main), plants.txt r2a–r2d |
| D1-59 | `scripts/hooks/turn_clock.sh` gives every turn the machine's clock and the wall-clock line | red.txt, plants.txt r3a–r3b, clock.txt (live, on a turn the user didn't type) |

Plants: 7 of 7 caught (plants.txt, at 8a97007f).

## Tests changed

- `tests/test_push_checks.py::test_the_linux_image_is_keyed_by_the_lock_and_the_recipe_never_a_tool_setting` (new): runs the script's own recipe block and `h=` line in a temp directory; a `[tool.mutmut]` edit keeps the key, a lock or recipe edit changes it.
- `tests/test_push_checks.py::_image_key` (new helper): extracts the recipe block with its `h=` line (the line alone sees an empty recipe).
- `tests/test_shell_edit_hook.py::test_a_piped_test_run_never_commits` (rows added): six deny rows (piped push, `git -C`, subshell, pipefail after the pipe, `set +o pipefail`, a piped ruff before a commit) and four allow rows (push to a log, pipefail first, a quoted `--body`, a plain push). Every earlier row is kept, unchanged.
- `tests/test_shell_edit_hook.py::test_every_turn_carries_the_machines_clock_and_the_wall_clock` (new): a fake ledger's line, its error, and its silence each reach `additionalContext`, with the date.
- `tests/test_shell_edit_hook.py::<module>` (module changed): imports `os` and `re`, and names `CLOCK`.

No test was weakened or deleted.
