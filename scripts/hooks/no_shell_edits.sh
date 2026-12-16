#!/bin/bash
# PreToolUse(Bash): the user's rule "use the Edit tool for code changes, not python/sed replace
# scripts" (retro 5.7b-2a). Refuses a command whose WRITE targets a repo source file: sed -i on
# it, a redirect into it, python's Path(it)/open(it, "w") beside a write. A repo path read or
# quoted elsewhere is fine (retro 5.8b hardening: a grep for "sed -i" in the ledger, and a
# scratchpad write whose text named tests/conftest.py, were refused). Scratchpad files are untouched.
# Wired in .claude/settings.local.json; tracked here so tests/test_shell_edit_hook.py holds it.
cmd=$(jq -r '.tool_input.command // empty')
# 1b-3b-2-4: the guarded paths were a list of folders and three root files, so a python edit of
# docker-compose.yml went through; now every tracked root file and every tracked top folder, read
# from git (the repo is the allow list), by a relative path or this checkout's absolute one
root=$(git -C "$(dirname "$0")" rev-parse --show-toplevel 2>/dev/null)
esc() { sed 's/[][\.*^$+?(){}|]/\\&/g'; }
tops=$([ -n "$root" ] && git -C "$root" ls-files 2>/dev/null | cut -d/ -f1 | sort -u | esc | paste -sd'|' -)
# no checkout to read: the fixed list, never an open door (security review)
[ -n "$tops" ] || tops='agents|api|connectors|docs|domain_packs?|evals|frontend|llm|memory|orchestrator|prompts|sandbox|scripts|tests|worker|[A-Za-z_-]+\.(md|toml|ya?ml|py)|Dockerfile|\.[a-z]+ignore'
src="($tops)(/[A-Za-z0-9_./-]+)?"
here="(\./|$(esc <<<"$root")/)?"
lead='(^|[[:space:];|&(`])'   # a command word starts here, never inside a quoted pattern
sed_i="${lead}sed +(-[A-Za-z]* +)*-i[^|;&]*[[:space:]\"']$here($src)"
redirect=">>? *[\"']?$here($src)([[:space:];|&\"')]|\$)"
# 1b-v-2: a copy into the repo (cp, mv, install: the target is the last word; tee: any file it names)
cmd_start='(^|[;|&(`] *)'   # the command itself, never an argument (`git mv` is git's)
copy="${cmd_start}(cp|mv|install)( [^|;&]*)? [\"']?$here($src)[\"']? *(\$|[|;&])"
tee="${lead}tee( +-[A-Za-z]+)* +[\"']?$here($src)"
# a repo path quoted whole anywhere in a command that writes (`p='x.yml'; open(p, 'w')` too)
py_target="[\"']$here($src)[\"']"
py_write="write_text\(|write_bytes\(|open\([^)]*['\"][wa]b?['\"]"
if grep -qE "$sed_i|$redirect|$copy|$tee" <<<"$cmd" || { grep -qE "$py_target" <<<"$cmd" && grep -qE "$py_write" <<<"$cmd"; }; then
  jq -n '{hookSpecificOutput: {hookEventName: "PreToolUse", permissionDecision: "deny",
    permissionDecisionReason: "Repo files change through the Edit/Write tools, not sed -i, redirects, cp/mv/tee or python write scripts (user rule). Scratchpad files are fine."}}'
fi
exit 0
