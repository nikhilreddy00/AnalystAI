#!/bin/bash
# PreToolUse(Bash): a gate's verdict read through a pipe is the pipe's last command's (P58-32:
# `pytest … | tail -1 && git commit` committed on red, 5.8b twice, 5.8c three times; retro 2-tools:
# `git push | tail` said exit 0 over a red pre-push). Two rules, by meaning:
#   1. a piped `git push` is refused: its status is whether the push happened (the pre-push gate);
#   2. a piped gate (GATES) followed by a commit or a push is refused: the commit runs on red.
# Either passes with `set -o pipefail` (or `-eo pipefail`) before the pipe. Reading a piped test
# run's output with nothing after it stays allowed.
# Known limits: quoted strings are dropped first (a -m or --body quoting a command is no command),
# so a command inside `bash -c "…"` or `eval "…"` is unread; an escaped quote, $'…' or a heredoc
# body can make a false deny.
# Wired in .claude/settings.local.json; tracked here so tests/test_shell_edit_hook.py holds it.
GATES='pytest|ruff|scripts/suite\.py|scripts/push_checks\.py|scripts/mutation\.py|\.githooks/pre-push'
cmd=$(jq -r '.tool_input.command // empty')
cmd=${cmd//2>&1/}                                             # a redirect, not a pipe
cmd=$(sed -E "s/'[^']*'//g; s/\"[^\"]*\"//g" <<<"$cmd")       # quoted text is no command

deny() {
  jq -n --arg r "$1" '{hookSpecificOutput: {hookEventName: "PreToolUse", permissionDecision: "deny",
    permissionDecisionReason: $r}}'
  exit 0
}
# `set -o pipefail` (or -eo, -euo …) in the text before the pipe that matched
guarded() { grep -qE 'set -[a-z]*o pipefail' <<<"${cmd%%"$1"*}"; }

push_re='git( -C [^ ]+)? push[^;&|]*\|[^|]'
if [[ $cmd =~ $push_re ]] && ! guarded "${BASH_REMATCH[0]}"; then
  deny "A piped git push returns the pipe's last status, so a red pre-push reads as pushed (P58-32). Run it as: git push > log 2>&1; echo \"push exit \$?\", then read the log."
fi
for act in "git commit" "git push"; do
  before=${cmd%%"$act"*}
  [ "$before" = "$cmd" ] && continue
  gate_re="($GATES)[^;&]*\|[^|]"
  if [[ $before =~ $gate_re ]] && ! guarded "${BASH_REMATCH[0]}"; then
    deny "A piped gate returns its pipe's last status, so the ${act#git } after it runs on red (P58-32). Run the gate as its own step (or > log 2>&1; echo \$?), read the result, then ${act#git }."
  fi
done
exit 0
