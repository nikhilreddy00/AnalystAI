#!/bin/bash
# PreToolUse(Bash): the user's rule "no pkill -f" (prose audit S3, 1b-3a). `pkill -f` matches the full
# command line, so it also kills the shell that ran it, or any process that merely names the pattern.
# Stop a stack with scripts/live_check/down.sh (by pid), a task with TaskStop. Refused only when pkill
# is the command itself (start, after ; & | ( or $(, sudo/xargs allowed); a quoted mention (a grep for
# the rule, a commit message) passes. Known limit: `bash -c "pkill -f x"` is not seen.
# Wired in .claude/settings.local.json; tracked here so tests/test_shell_edit_hook.py holds it.
cmd=$(jq -r '.tool_input.command // empty')
word='(^|[;&|(]|\$\()[[:space:]]*((sudo|xargs)[[:space:]]+)?pkill'
full='([[:space:]]+-[^[:space:];&|]*)*[[:space:]]+(-[A-Za-z0-9]*f[A-Za-z0-9]*|--full)([[:space:]]|$)'
if grep -qE "$word$full" <<<"$cmd"; then
  jq -n '{hookSpecificOutput: {hookEventName: "PreToolUse", permissionDecision: "deny",
    permissionDecisionReason: "pkill -f is banned in this repo (user rule): it matches full command lines, the caller'"'"'s shell included. Stop a stack with scripts/live_check/down.sh, a task with TaskStop."}}'
fi
exit 0
