#!/bin/bash
# PreToolUse(Bash): the user's rule "repo files change through the Edit/Write tools, not python/sed
# replace scripts" (retro 5.7b-2a). Refuses a command whose WRITE targets a repo file: sed -i on
# it, a redirect into it, cp/mv/install/tee onto it, a python write whose target is a repo path or
# a name bound to one. Scratchpad files are untouched. P58-38's history (5.8b hardening, 1b-v-2,
# 1b-3b-2-4): each pass patched the latest example, refusing text that only named a write and
# missing code it couldn't see. So it reads what runs, by meaning:
# - a heredoc body is text only when its own command takes text (git commit/tag, gh, `cat >`);
#   every other body is code (`| sh`, `python -`, `python -c "$(cat <<…)"`)
# - a scratch script a command runs (`python f.py`, `uv run python f.py`) is read as code; the
#   repo's own scripts are reviewed code and aren't read
# Known limits: modules a script imports, a script that runs another, two heredocs on one line.
# FROZEN (1b-3b-2-4 retro): this refuses the common spellings before they run, nothing more. Text
# can't say what bash will write (the audit found ten more escapes), so the guarantee is
# scripts/hooks/shell_writes.py, which compares the working tree after each call. A write this
# misses is that hook's job: patch this only for a false refusal, never for a miss.
# Wired in .claude/settings.local.json; tracked here so tests/test_shell_edit_hook.py holds it.
input=$(cat)
cmd=$(jq -r '.tool_input.command // empty' <<<"$input")
cwd=$(jq -r '.cwd // empty' <<<"$input"); [ -n "$cwd" ] || cwd=$PWD
# the guarded names: every tracked top-level name (git's list), by a relative or this checkout's
# absolute path; no checkout to read: a fixed list, never an open door
root=$(git -C "$(dirname "$0")" rev-parse --show-toplevel 2>/dev/null)
esc() { sed 's/[][\.*^$+?(){}|]/\\&/g'; }
tops=$([ -n "$root" ] && git -C "$root" ls-files 2>/dev/null | cut -d/ -f1 | sort -u | esc | paste -sd'|' -)
[ -n "$tops" ] || tops='agents|api|connectors|docs|domain_packs?|evals|frontend|llm|memory|orchestrator|prompts|sandbox|scripts|tests|worker|[A-Za-z_-]+\.(md|toml|ya?ml|py)|Dockerfile|\.[a-z]+ignore'
src="($tops)(/[A-Za-z0-9_./-]+)?"
here="(\./|$(esc <<<"$root")/)?"

# what runs: text heredoc bodies out (the opener line stays: its own redirect is still read)
code=$(awk '
  h { t = $0; if (tabs) sub(/^\t+/, "", t); if (t == d) h = 0; else if (!text) print; next }
  { print
    if (match($0, /<<-?[[:space:]]*["'"'"']?[A-Za-z_][A-Za-z0-9_]*/)) {
      pre = substr($0, 1, RSTART - 1); post = substr($0, RSTART + RLENGTH)
      d = substr($0, RSTART, RLENGTH); tabs = (d ~ /^<<-/)
      sub(/^<<-?[[:space:]]*["'"'"']?/, "", d); h = 1
      n = split(pre, seg, /&&|\|\||;|\|/); s = seg[n]; sub(/^[[:space:]]+/, "", s)
      text = (s ~ /^(git[[:space:]]+(commit|tag)|gh[[:space:]])/) || (s ~ /^cat([[:space:]]|$)/ && (s ~ />/ || post ~ />/)) } }' <<<"$cmd")
# + every scratch script it runs, read as code
while read -r f; do
  [ -n "$f" ] || continue
  case $f in /*) ;; *) f=$cwd/$f ;; esac
  [ -f "$f" ] || continue
  real=$(cd "$(dirname "$f")" && pwd -P)/$(basename "$f")
  [ -n "$root" ] && case $real in "$root"/*) continue ;; esac
  code+=$'\n'$(cat "$f")
done < <(grep -oE "(^|[;&|(\`] *)(uv +run +([^ ;&|]+ +)*)?python[0-9.]* +(-[A-Za-z]+ +)*[^ ;&|<>-][^ ;&|<>]*\.py" <<<"$code" | awk '{print $NF}')

# a command that cds out of the repo writes its relative paths there: only this checkout's
# absolute paths are the repo's then (`cd ~/copy && sed -i … Dockerfile` is a copy's file)
while read -r d; do
  [ -n "$d" ] || continue
  d=${d/#\~/$HOME}; case $d in /*) ;; *) d=$cwd/$d ;; esac
  real=$(cd "$d" 2>/dev/null && pwd -P) || continue
  [ -n "$root" ] && case $real/ in "$root"/*) continue ;; esac
  here="$(esc <<<"$root")/"
done < <(grep -oE "(^|[;&|(] *)cd +[^ ;&|)]+" <<<"$code" | awk '{print $NF}')

lead='(^|[[:space:];|&(`])'   # a command word starts here, never inside a quoted pattern
sed_i="${lead}sed +(-[A-Za-z]* +)*-i[^|;&]*[[:space:]\"']$here($src)"
redirect=">>? *[\"']?$here($src)([[:space:];|&\"')]|\$)"
cmd_start='(^|[;|&(`] *)'   # the command itself, never an argument (`git mv` is git's)
copy="${cmd_start}(cp|mv|install)( [^|;&]*)? [\"']?$here($src)[\"']? *(\$|[|;&])"
tee="${lead}tee( +-[A-Za-z]+)* +[\"']?$here($src)"
# python: the write's own target is a repo path, or a name bound to one (`p = 'x.yml'`)
quoted="[\"']$here($src)[\"']"
names=$(grep -oE "(^|[^A-Za-z0-9_.])[A-Za-z_][A-Za-z0-9_]* *= *((pathlib\.)?Path\( *)?$quoted" <<<"$code" \
  | sed -E 's/^[^A-Za-z_]//; s/ *=.*//' | sort -u | paste -sd'|' -)
target="$quoted"; named=""
[ -n "$names" ] && { target="($quoted|($names)[^A-Za-z0-9_.(])"; named="|(^|[^A-Za-z0-9_.])($names)\.(write_text|write_bytes)\(|(^|[^A-Za-z0-9_.])($names)\.open\( *[\"'][wax]"; }
py="open\( *$target *,?[^)]*[\"'][wax]b?\+?[\"']|Path\( *$quoted *\)\.(write_text|write_bytes|open\( *[\"'][wax])$named"
if grep -qE "$sed_i|$redirect|$copy|$tee|$py" <<<"$code"; then
  jq -n '{hookSpecificOutput: {hookEventName: "PreToolUse", permissionDecision: "deny",
    permissionDecisionReason: "Repo files change through the Edit/Write tools, not sed -i, redirects, cp/mv/tee or python write scripts (user rule). Scratchpad files are fine."}}'
fi
exit 0
