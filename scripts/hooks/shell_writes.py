#!/usr/bin/env python3
"""A shell write into the repo, caught by what changed (P58-38's fifth round, 1b-3b-2-4 retro).

The user's rule: repo files change through the Edit/Write tools. `no_shell_edits.sh` refuses the
common spellings before they run; it guessed from the command's text, and each of five rounds
patched the examples in sight and moved the hole. This hook is the guarantee: after each Bash
call (and at Stop) it compares the working tree with what it was after the last tool call.

- State: path -> blob hash of every non-ignored dirty or untracked file, plus the guard's own
  gitignored wiring (.claude/settings.local.json, .claude/hooks/*); "deleted" for a gone file.
  Each content is kept under <git-dir>/aai-shell/pre/<hash> (up to 10 MiB), so a write can be
  undone. The repos: $CLAUDE_PROJECT_DIR and the input cwd's checkout when it is another one.
- Edit|Write|NotebookEdit: that file's new entry is taken in (the tool's edit is the rule kept).
- Bash, Stop: a changed path whose content is now HEAD's (or gone with git's deletion staged)
  is git's own work (checkout, switch, reset, restore, merge, pull, rebase): passed, but told
  when it threw work away. Any other change: `decision: block` naming the restore. No command
  text is read. Stop with stop_hook_active says it as a systemMessage (a block would loop).
- SessionStart: the state is now (between sessions only the user edits); unused pre-images go.

Known limits: a write committed in the same command (its content is HEAD's); reported though
git did it: `git stash pop|apply`, `git apply`, `cherry-pick -n`, a merge or rebase stopped on
conflicts (say so); parallel agents in one checkout share the state ("since the last tool
call"); a checkout neither the project nor the cwd names. git missing: exit 2 (the model reads it).
"""
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

MAX_PRE = 10 * 2**20
LOCK_WAIT_S, LOCK_STALE_S = 2.0, 10.0
GUARDED = (".claude/settings.local.json",)


def git(root: Path, *args: str, stdin: str | None = None) -> str:
    return subprocess.run(["git", "-C", str(root), *args], input=stdin, capture_output=True,
                          text=True, check=True).stdout


def toplevel(path: str) -> Path | None:
    try:
        return Path(git(Path(path), "rev-parse", "--show-toplevel").strip())
    except (subprocess.CalledProcessError, NotADirectoryError, FileNotFoundError) as e:
        if isinstance(e, FileNotFoundError) and e.filename == "git":
            raise
        return None   # not a checkout (a cwd of /tmp): nothing to guard there


def snapshot(root: Path, store: Path) -> dict[str, str]:
    raw = subprocess.run(["git", "-C", str(root), "status", "--porcelain=v1", "-z",
                          "--untracked-files=all"], capture_output=True, check=True).stdout
    parts, paths = raw.split(b"\0"), []
    i = 0
    while i < len(parts):
        entry = parts[i]
        if entry:
            paths.append(entry[3:].decode())
            if entry[:1] in (b"R", b"C"):
                i += 1   # the next part is the rename's source
        i += 1
    hooks = root / ".claude" / "hooks"
    paths += [p for p in GUARDED if (root / p).exists()]
    paths += sorted(str(p.relative_to(root)) for p in hooks.glob("*")) if hooks.is_dir() else []
    files = [p for p in dict.fromkeys(paths) if (root / p).is_file()]
    hashes = git(root, "hash-object", "--stdin-paths", stdin="\n".join(files)).split() if files else []
    state = {p: "deleted" for p in paths}
    state.update(zip(files, hashes))
    pre = store / "pre"
    pre.mkdir(parents=True, exist_ok=True)
    for p, h in zip(files, hashes):
        if not (pre / h).exists() and (root / p).stat().st_size <= MAX_PRE:
            shutil.copyfile(root / p, pre / f"{h}.tmp")
            os.replace(pre / f"{h}.tmp", pre / h)
    return state


class Lock:
    def __init__(self, store: Path):
        self.dir = store / "lock"

    def __enter__(self):
        end = time.time() + LOCK_WAIT_S
        while True:
            try:
                self.dir.mkdir(parents=True)
                (self.dir / "owner").write_text(f"{os.getpid()} {time.time()}")
                return self
            except FileExistsError:
                if self._stale():
                    shutil.rmtree(self.dir, ignore_errors=True)
                    continue
                if time.time() > end:
                    raise TimeoutError(f"the shell-write state lock {self.dir} is held")
                time.sleep(0.02)

    def _stale(self) -> bool:
        try:
            pid, at = (self.dir / "owner").read_text().split()
            os.kill(int(pid), 0)
            return time.time() - float(at) > LOCK_STALE_S
        except (ProcessLookupError, ValueError):
            return True   # its owner is dead, or it died before writing one
        except FileNotFoundError:
            return time.time() - self.dir.stat().st_mtime > LOCK_STALE_S if self.dir.exists() else True
        except PermissionError:
            return False

    def __exit__(self, *exc):
        shutil.rmtree(self.dir, ignore_errors=True)


def head_blobs(root: Path, paths: list[str]) -> dict[str, str]:
    if not paths:
        return {}
    out = subprocess.run(["git", "-C", str(root), "ls-tree", "-z", "HEAD", "--", *paths],
                         capture_output=True, text=True).stdout   # no HEAD yet: nothing is HEAD's
    return {ln.split("\t", 1)[1]: ln.split()[2] for ln in out.split("\0") if "\t" in ln}


def staged_deletions(root: Path, paths: list[str]) -> set[str]:
    out = git(root, "diff", "--cached", "--name-only", "--diff-filter=D", "-z", "--", *paths)
    return set(filter(None, out.split("\0")))


def judge(root: Path, store: Path, old: dict[str, str], now: dict[str, str], reported: dict):
    """(blocked lines, told lines) for every path whose content changed since `old`. `reported`
    holds what each blocked path held before: putting that back is the restore, not a write."""
    changed = sorted(p for p in old.keys() | now.keys() if old.get(p) != now.get(p))
    head = head_blobs(root, changed)
    gone_by_git = staged_deletions(root, changed) if changed else set()
    blocked, told = [], []
    for p in changed:
        before, after = old.get(p), now.get(p)
        undo = reported.pop(p, None)   # [what was blocked, what it held]: one use only
        if undo == [before, after] and not p.startswith(".claude/"):
            continue   # the blocked change, undone as the report said
        pre = store / "pre" / before if before and before != "deleted" else None
        kept = pre if pre and pre.exists() else None
        if after is None or after == head.get(p) or (after == "deleted" and (p not in head or p in gone_by_git)):
            lost = before not in (None, head.get(p))   # a commit of the same content loses nothing
            if kept and lost and not p.startswith(".claude/"):
                told.append(f"{p}: now {'gone' if after == 'deleted' else 'as HEAD has it'}; "
                            f"what it held, pre-image: {kept}")
            elif p.startswith(".claude/"):
                blocked.append(f"{p}: changed by a shell command"
                               + (f" (restore: Read, then Write it back from {kept} )" if kept else ""))
            continue
        reported[p] = [after, before]
        if kept:   # through the tools, as the rule says (the text hook refuses a cp into the repo)
            blocked.append(f"{p} (restore: Read, then Write it back from {kept} )")
        else:
            blocked.append(f"{p} (restore: `{f'git checkout -- {p}' if p in head else f'rm {p}'}`)")
    return blocked, told


def main() -> int:
    data = json.load(sys.stdin)
    event, tool = data.get("hook_event_name", ""), data.get("tool_name", "")
    roots = [r for r in dict.fromkeys(
        filter(None, (toplevel(d) for d in (os.environ.get("CLAUDE_PROJECT_DIR"), data.get("cwd")) if d)))]
    blocked, told = [], []
    for root in roots:
        store = Path(git(root, "rev-parse", "--absolute-git-dir").strip()) / "aai-shell"
        store.mkdir(parents=True, exist_ok=True)
        state_file = store / "state.json"
        with Lock(store):
            saved = json.loads(state_file.read_text()) if state_file.exists() else None
            old = saved.get("files", saved) if saved else None   # the first version kept files only
            reported = saved.get("reported", {}) if saved else {}
            now = snapshot(root, store)
            if event == "SessionStart":
                keep = set(now.values()) | set((old or {}).values()) | {h for pair in reported.values() for h in pair if h}
                for f in (store / "pre").iterdir():
                    if f.name not in keep:
                        f.unlink(missing_ok=True)
                new, reported = now, {}
            elif tool in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
                new = dict(old or now)
                target = data.get("tool_input", {})
                target = target.get("file_path") or target.get("notebook_path") or ""
                rel = os.path.relpath(Path(target).resolve(), root.resolve()) if target else ""
                if rel and not rel.startswith(".."):
                    new.pop(rel, None)
                    reported.pop(rel, None)   # restored (or changed) through the tool
                    if rel in now:
                        new[rel] = now[rel]
            else:   # Bash, Stop: everything that changed since the last tool call
                if old is not None:
                    b, t = judge(root, store, old, now, reported)
                    blocked += [f"{root.name}/{x}" if len(roots) > 1 else x for x in b]
                    told += t
                new = now
            tmp = state_file.with_suffix(f".{os.getpid()}")
            tmp.write_text(json.dumps({"files": new, "reported": reported}))
            os.replace(tmp, state_file)
    if blocked:
        reason = ("Changed in the repo since the last tool call, not by Edit/Write:\n"
                  + "\n".join(f"- {b}" for b in blocked)
                  + "\nRepo files change through Edit/Write: restore each, then make the edit with "
                    "Edit. If git did it (stash pop, apply, a conflicted merge) or a generator wrote "
                    "its output, say so instead." + ("\n" + "\n".join(told) if told else ""))
        if event == "Stop" and data.get("stop_hook_active"):
            print(json.dumps({"systemMessage": reason}))
        else:
            print(json.dumps({"decision": "block", "reason": reason}))
    elif told:
        text = "Back as HEAD has them (git did it, or a new file was deleted), work they held kept:\n" + "\n".join(f"- {t}" for t in told)
        if event == "Stop":
            print(json.dumps({"systemMessage": text}))
        else:
            print(json.dumps({"hookSpecificOutput": {"hookEventName": event,
                                                     "additionalContext": text}}))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except FileNotFoundError as e:
        if e.filename == "git":
            print("shell_writes: git is not on PATH, so repo writes are not checked", file=sys.stderr)
            sys.exit(2)
        raise
    except (TimeoutError, subprocess.CalledProcessError, json.JSONDecodeError) as e:
        print(f"shell_writes: repo writes not checked: {e}", file=sys.stderr)
        sys.exit(2)
