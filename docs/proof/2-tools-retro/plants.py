# The 2-tools retro plants: `uv run python scripts/mutation.py --plants docs/proof/2-tools-retro/plants.py`
# (its output is plants.txt). Each changes behaviour and names the tests that must catch it.
# The value is read as a literal: no names, no calls.
PLANTS = [
    {"name": "r1 the key hashes pyproject again", "file": "scripts/linux_tests.sh",
     "old": "h=$( (cat uv.lock; printf", "new": "h=$( (cat pyproject.toml uv.lock; printf",
     "tests": ["tests/test_push_checks.py::test_the_linux_image_is_keyed_by_the_lock_and_the_recipe_never_a_tool_setting"]},
    {"name": "r2a a piped push allowed", "file": "scripts/hooks/no_piped_test_commit.sh",
     "old": "if [[ $cmd =~ $push_re ]] && ! guarded", "new": "if false && ! guarded",
     "tests": ["tests/test_shell_edit_hook.py::test_a_piped_test_run_never_commits"]},
    {"name": "r2b quoted text read as a command", "file": "scripts/hooks/no_piped_test_commit.sh",
     "old": "cmd=$(sed -E \"s/'[^']*'//g; s/\\\"[^\\\"]*\\\"//g\" <<<\"$cmd\")", "new": "",
     "tests": ["tests/test_shell_edit_hook.py::test_a_piped_test_run_never_commits"]},
    {"name": "r2c pipefail matched as a bare word", "file": "scripts/hooks/no_piped_test_commit.sh",
     "old": "grep -qE 'set -[a-z]*o pipefail'", "new": "grep -qE 'pipefail'",
     "tests": ["tests/test_shell_edit_hook.py::test_a_piped_test_run_never_commits"]},
    {"name": "r2d only pytest is a gate", "file": "scripts/hooks/no_piped_test_commit.sh",
     "old": "GATES='pytest|ruff|", "new": "GATES='pytest|ruffXX|",
     "tests": ["tests/test_shell_edit_hook.py::test_a_piped_test_run_never_commits"]},
    {"name": "r3a ledger's error dropped", "file": "scripts/hooks/turn_clock.sh",
     "old": "--wall-clock main}\" 2>&1)", "new": "--wall-clock main}\" 2>/dev/null)",
     "tests": ["tests/test_shell_edit_hook.py::test_every_turn_carries_the_machines_clock_and_the_wall_clock"]},
    {"name": "r3b an empty ledger line said as nothing", "file": "scripts/hooks/turn_clock.sh",
     "old": "[ -n \"$clock\" ] || clock=", "new": "[ -n \"$clock\" ] || noclock=",
     "tests": ["tests/test_shell_edit_hook.py::test_every_turn_carries_the_machines_clock_and_the_wall_clock"]},
]
