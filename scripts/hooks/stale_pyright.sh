#!/bin/bash
# SessionStart (also on /clear): P58-37 recurred (5.8c Part 5): the editor's Pyright is a child of the
# Claude Code process, which lives across /clear, and reads [tool.pyright] once at its start. A server
# from before the config's last change still floods every edit with false "could not be resolved".
# Wired in .claude/settings.local.json; tracked here so tests/test_shell_edit_hook.py holds it.
# PYRIGHT_STARTS (epoch seconds, space-separated) stands in for the running servers in tests.
cd "${CLAUDE_PROJECT_DIR:-.}" || exit 0
# the [tool.pyright] section's whole history (1b-v-2: a line pattern missed a new key in it)
changed=$(git log -1 --format=%ct -s -L '/^\[tool\.pyright\]/,/^\[/:pyproject.toml' 2>/dev/null)
[ -n "$changed" ] || exit 0
starts=${PYRIGHT_STARTS-$(for p in $(pgrep -f pyright-langserver); do
  date -j -f "%a %b %d %T %Y" "$(ps -o lstart= -p "$p" | xargs)" +%s 2>/dev/null; done)}
for s in $starts; do
  if [ "$s" -lt "$changed" ]; then
    echo "The editor's Pyright started before [tool.pyright] last changed: its diagnostics are stale" \
      "(false 'could not be resolved'). Ask the user to restart Claude Code; /clear keeps the server (P58-37)."
    exit 0
  fi
done
exit 0
