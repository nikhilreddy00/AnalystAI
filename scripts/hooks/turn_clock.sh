#!/bin/bash
# UserPromptSubmit: every turn (the user's and a wakeup's) carries the machine's clock and the
# session's wall clock from `ledger.py --wall-clock main`, or ledger's own error (plan mode, before
# a branch's first commit), never nothing. Retro 2-tools (D1-59, the 11th): the hours said at two
# step gates were read off ScheduleWakeup's replies, whose times ran an hour ahead of `date`.
# This fixes that one source of the session's sense of time, not the class.
# Wired in .claude/settings.local.json; tracked here so tests/test_shell_edit_hook.py holds it.
# LEDGER_CMD replaces the ledger call (the test).
cd "${CLAUDE_PROJECT_DIR:-$(dirname "$0")/../..}" 2>/dev/null || true
now=$(date '+%Y-%m-%d %H:%M %Z')
clock=$(bash -c "${LEDGER_CMD:-uv run --quiet python scripts/ledger.py --wall-clock main}" 2>&1)
clock=$(printf '%s\n' "$clock" | grep -v '^\s*$' | tail -1)
[ -n "$clock" ] || clock="ledger.py --wall-clock printed nothing"
jq -n --arg c "Now: $now (the machine's clock; a wakeup reply's own times are not it). Session: $clock" \
  '{hookSpecificOutput: {hookEventName: "UserPromptSubmit", additionalContext: $c}}'
