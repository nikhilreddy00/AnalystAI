#!/bin/bash
# SessionStart (also on /clear): P58-37 recurred (5.8c Part 5): the editor's Pyright is a child of the
# Claude Code process, which lives across /clear, and reads [tool.pyright] once at its start. A server
# from before the config's last change still floods every edit with false "could not be resolved".
# Wired in .claude/settings.local.json; tracked here so tests/test_shell_edit_hook.py holds it.
# PYRIGHT_STARTS (epoch seconds, space-separated) stands in for the running servers in tests.
cd "${CLAUDE_PROJECT_DIR:-.}" || exit 0
# the [tool.pyright] section's whole history (1b-v-2: a line pattern missed a new key in it), its
# lines counted here so a last section has an end too (a `/^\[/` end matched nothing there)
range=$(awk '/^\[tool\.pyright\]/ { s = NR; next } s && !e && /^\[/ { e = NR - 1 }
  END { if (s) print s "," (e ? e : NR) }' pyproject.toml 2>/dev/null)
[ -n "$range" ] || exit 0   # no [tool.pyright]: nothing to go stale
if ! changed=$(git log -1 --format=%ct -s -L "$range:pyproject.toml" 2>&1) || ! [[ $changed =~ ^[0-9]+$ ]]; then
  echo "stale_pyright.sh: can't date [tool.pyright] ($changed): restart Claude Code if you changed it (P58-37)"
  exit 0
fi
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
