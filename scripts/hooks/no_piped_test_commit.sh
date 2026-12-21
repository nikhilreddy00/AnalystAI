#!/bin/bash
# PreToolUse(Bash): a gate's verdict read through a pipe is the pipe's last command's (P58-32:
# `pytest … | tail -1 && git commit` committed on red, 5.8b twice, 5.8c three times; retro 2-tools:
# `git push | tail` said exit 0 over a red pre-push). Two rules, by meaning:
#   1. a piped `git push` is refused: its status is whether the push happened (the pre-push gate);
#   2. a pipeline that starts with a gate (GATES), followed by a commit or a push, is refused.
# `git -C dir` / `git -c k=v` before the verb are the same command. Either passes when the last
# `set ±o pipefail` before the pipe is `-o` (or -eo, -euo). Reading a piped test run's output with
# nothing after it stays allowed.
# Known limits: quoted text is dropped first (a -m or --body quoting a command is no command), so
# a command inside `bash -c "…"` or `eval "…"` is unread; an escaped quote can make a false deny;
# pipefail set inside a subshell `( … )` is read as set.
# Wired in .claude/settings.local.json; tracked here so tests/test_shell_edit_hook.py holds it.
GATES='pytest|ruff|scripts/suite\.py|scripts/push_checks\.py|scripts/mutation\.py|scripts/linux_tests\.sh|\.githooks/pre-push'
command -v jq >/dev/null || { echo "no_piped_test_commit: jq missing, so this guard can't read the command; install jq" >&2; exit 2; }
cmd=$(jq -r '.tool_input.command // empty')
nl=$'\n'
cmd=${cmd//[0-9]>&[0-9]/}; cmd=${cmd//>&[0-9]/}                 # a redirect, not a pipe
q_re="(\"[^\"]*\"|'[^']*')"                                     # leftmost quote first, across lines
while [[ $cmd =~ $q_re ]]; do cmd=${cmd/"${BASH_REMATCH[0]}"/Q}; done   # a word: `-C "$d"` keeps its argument

deny() {
  jq -n --arg r "$1" '{hookSpecificOutput: {hookEventName: "PreToolUse", permissionDecision: "deny",
    permissionDecisionReason: $r}}'
  exit 0
}
# the last `set ±o pipefail` before the matched pipe is the -o form
guarded() {
  local last
  last=$(grep -oE 'set [-+][a-z]*o pipefail' <<<"${cmd%%"$1"*}" | tail -1)
  [[ $last == "set -"* ]]
}
git_re="git( +-[Cc] +[^ ${nl}]+)* +"
push_re="${git_re}push[^;&|${nl}]*\|[^|]"
if [[ $cmd =~ $push_re ]] && ! guarded "${BASH_REMATCH[0]}"; then
  deny "A piped git push returns the pipe's last status, so a red pre-push reads as pushed (P58-32). Run it as: git push > log 2>&1; echo \"push exit \$?\", then read the log."
fi
act_re="^(.*)${git_re}(commit|push)"                              # the last one: all text before it
if [[ $cmd =~ $act_re ]]; then
  act=${BASH_REMATCH[3]}
  before=${BASH_REMATCH[1]}
  # a pipeline's first command is the gate (env assignments, `uv run`, `python -m`, `bash`/`sh` before it)
  gate_re="(^|[;&|(${nl}])[[:space:]]*([A-Za-z_][A-Za-z0-9_]*=[^ ]* +)*(uv run( +--?[a-z-]+)* +)?(python3?( +-m)? +|(ba)?sh +)?($GATES)([[:space:]][^;&|${nl}]*)?\|[^|]"
  if [[ $before =~ $gate_re ]] && ! guarded "${BASH_REMATCH[0]}"; then
    deny "A piped gate returns its pipe's last status, so the $act after it runs on red (P58-32). Run the gate as its own step (or > log 2>&1; echo \$?), read the result, then $act."
  fi
fi
exit 0
