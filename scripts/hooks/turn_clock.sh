#!/bin/bash
# UserPromptSubmit: every turn (the user's and a wakeup's) carries the machine's clock and the
# session's wall clock from `ledger.py --wall-clock` (its base: BASE, origin/main; never local
# main, D1-59), or ledger's own error (plan mode, before
# a branch's first commit), never nothing. Retro 2-tools (D1-59, the 11th): the hours said at two
# step gates were read off ScheduleWakeup's replies, whose times ran an hour ahead of `date`.
# This fixes that one source of the session's sense of time, not the class.
# Wired in .claude/settings.local.json with a 15 s timeout (a hung uv injects nothing, said by
# Claude Code); tracked here so tests/test_shell_edit_hook.py holds it. Always exits 0: a hook's
# exit 2 would block the prompt. LEDGER_CMD replaces the ledger call (the test).
cd "${CLAUDE_PROJECT_DIR:-$(dirname "$0")/../..}" 2>/dev/null || true
now=$(date '+%Y-%m-%d %H:%M %Z')
out=$(bash -c "${LEDGER_CMD:-uv run --quiet python scripts/ledger.py --wall-clock}" 2>&1)
clock=$(grep -m1 '^Wall clock:' <<<"$out" || grep -v '^\s*$' <<<"$out" | tail -1)
[ -n "$clock" ] || clock="ledger.py --wall-clock printed nothing"
c="Now: $now (the machine's clock; a wakeup reply's own times are not it). Session: $clock"
if command -v jq >/dev/null; then
  jq -n --arg c "$c" '{hookSpecificOutput: {hookEventName: "UserPromptSubmit", additionalContext: $c}}'
else
  echo "$c (turn_clock: jq missing, sent as plain text)"   # plain stdout is context too
fi
exit 0
