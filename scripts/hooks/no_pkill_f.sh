#!/bin/bash
# PreToolUse(Bash): the user's rule "no pkill -f" (prose audit S3, 1b-3a). `pkill -f` matches the full
# command line, so it also kills the shell that ran it, or any process that merely names the pattern.
# Stop a stack with scripts/live_check/down.sh (by pid), a task with TaskStop.
# Heredoc bodies and quoted text are taken out first (a grep for the rule, a commit message: they name it, never run it);
# then any `pkill` word left (a path, sudo, nohup, `then`, a backtick: every command position) whose
# own command (up to ; & | ` ) or a newline) carries an f flag or --full is refused. Known limit: a
# command inside quotes (`bash -c "pkill -f x"`) is taken out with them. Unreadable input or no jq
# blocks (exit 2): an empty command read as allowed (1b-3a review).
# Wired in .claude/settings.local.json; tracked here so tests/test_shell_edit_hook.py holds it.
command -v jq >/dev/null || { echo "no_pkill_f: jq is missing, so the command can't be read" >&2; exit 2; }
cmd=$(jq -r '.tool_input.command // empty') || { echo "no_pkill_f: unreadable hook input" >&2; exit 2; }
# heredoc bodies out (a commit message is text; 1b-3a: this hook refused its own branch's commit)
no_heredocs=$(awk '
  h { t = $0; if (tabs) sub(/^\t+/, "", t); if (t == d) h = 0; next }
  { print
    if (match($0, /<<-?[[:space:]]*["'"'"']?[A-Za-z_][A-Za-z0-9_]*/)) {
      d = substr($0, RSTART, RLENGTH); tabs = (d ~ /^<<-/)
      sub(/^<<-?[[:space:]]*["'"'"']?/, "", d); h = 1 } }' <<<"$cmd")
bare=$(sed -E "s/'[^']*'//g; s/\"([^\"\\\\]|\\\\.)*\"//g" <<<"$no_heredocs")
if grep -qE '(^|[^[:alnum:]_.-])pkill([[:space:]]+[^;&|`)[:space:]]+)*[[:space:]]+(-[A-Za-z0-9]*f[A-Za-z0-9]*|--full)([[:space:];&|`)]|$)' <<<"$bare"; then
  jq -n '{hookSpecificOutput: {hookEventName: "PreToolUse", permissionDecision: "deny",
    permissionDecisionReason: "pkill -f is banned in this repo (user rule): it matches full command lines, the caller'"'"'s shell included. Stop a stack with scripts/live_check/down.sh, a task with TaskStop."}}'
fi
exit 0
