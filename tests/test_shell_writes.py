"""scripts/hooks/shell_writes.py: a shell write into the repo is caught by what changed, never
guessed from the command's text (P58-38: five rounds of text patterns, each moving the hole).
Each test runs real commands in a temp repo and feeds the hook the JSON Claude Code sends."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

HOOK = Path(__file__).resolve().parents[1] / "scripts" / "hooks" / "shell_writes.py"


def _git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                          check=True).stdout


@pytest.fixture(autouse=True)
def git_as_on_ci(monkeypatch):
    """Every git this file starts runs as on CI's runner: no machine config, and no identity git
    guesses from the account or the host (PR #64's first CI run: a commit here passed on the Mac
    on the machine's identity, and CI's runner has none). Pattern: tests/test_evidence.py GIT_ENV."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "user.useConfigOnly")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "true")
    for name in ("EMAIL", "GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME",
                 "GIT_COMMITTER_EMAIL"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def repo(tmp_path, git_as_on_ci):
    root = tmp_path / "r"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.name", "t")   # the repo's own: every commit here has it
    _git(root, "config", "user.email", "t@t")
    (root / ".gitignore").write_text("ignored/\n.claude/\n")
    (root / "a.txt").write_text("one\n")
    (root / "b.txt").write_text("two\n")
    (root / ".claude" / "hooks").mkdir(parents=True)
    (root / ".claude" / "settings.local.json").write_text("{}\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "c1")
    (root / "a.txt").write_text("one\nthree\n")
    _git(root, "commit", "-qam", "c2")
    hook(root, "SessionStart", source="startup")
    return root


def hook(root, event, tool=None, cwd=None, env=None, **extra):
    payload = {"hook_event_name": event, "cwd": str(cwd or root), "session_id": "s", **extra}
    if tool:
        payload["tool_name"] = tool
    r = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(payload), text=True,
                       capture_output=True, env={**os.environ, "CLAUDE_PROJECT_DIR": str(root),
                                                 **(env or {})})
    out = json.loads(r.stdout) if r.stdout.strip() else None
    return r.returncode, out, r.stderr


def sh(root, cmd):
    subprocess.run(["bash", "-c", cmd], cwd=root, check=True, capture_output=True)
    return hook(root, "PostToolUse", "Bash", tool_input={"command": cmd})


def edit(root, rel, text):
    (root / rel).write_text(text)   # what the Edit tool does, then its PostToolUse
    return hook(root, "PostToolUse", "Edit", tool_input={"file_path": str(root / rel)})


def blocked(result, path):
    code, out, _ = result
    return code == 0 and out and out.get("decision") == "block" and path in out["reason"]


def silent(result):
    return result[0] == 0 and result[1] is None


@pytest.mark.parametrize("cmd", [
    "sed -i.bak 's/one/ONE/' a.txt && rm a.txt.bak",
    "S=$(mktemp -d); printf \"open('a.txt','w').write('x')\" > $S/n.py; python3 $S/n.py",
    "(cd /tmp && ls >/dev/null); printf x > a.txt",
    "S=$(mktemp -d); printf \"open('a.txt','w').write('x')\" > \"$S/w.py\"; python3 \"$S/w.py\"",
    "cat <<'EOF' | sh 2>&1\nprintf x > a.txt\nEOF",
    "perl -pi -e 's/one/1/' a.txt",
    "git show HEAD~1:a.txt > a.txt",
])
def test_a_shell_write_is_blocked_however_it_was_spelled(repo, cmd):
    """The reviewers' escapes of the text hook, each run for real."""
    assert blocked(sh(repo, cmd), "a.txt")


def test_the_restore_it_names_gives_back_what_was_there(repo):
    edit(repo, "b.txt", "two\nmine\n")   # an Edit-tool change, then a shell write over it
    code, out, _ = sh(repo, "printf gone > b.txt")
    assert code == 0 and out["decision"] == "block"
    line = next(ln for ln in out["reason"].splitlines() if "b.txt" in ln)
    pre = Path(line.split("Write it back from ")[1].split()[0])   # the rule's own way: Write
    assert silent(edit(repo, "b.txt", pre.read_text()))
    assert silent(sh(repo, "true"))
    assert (repo / "b.txt").read_text() == "two\nmine\n"
    code, out, _ = sh(repo, "printf new > c.txt")   # a new file: its restore is a plain rm
    assert "c.txt (restore: `rm c.txt`)" in out["reason"]
    assert silent(sh(repo, "rm c.txt"))   # following the advice is no new write


def test_tool_edits_and_what_git_puts_back_are_silent(repo):
    assert silent(edit(repo, "b.txt", "two\nedited\n"))
    code, out, _ = sh(repo, "git stash -q")   # the work back to HEAD: told, never blocked
    assert code == 0 and "decision" not in out and "b.txt" in str(out)
    assert silent(sh(repo, "git checkout -q HEAD~1 -- a.txt && git checkout -q HEAD -- a.txt"))
    assert silent(sh(repo, "git switch -q -c other && git switch -q main"))
    assert silent(sh(repo, "mkdir -p ignored && printf x > ignored/f"))
    assert silent(edit(repo, "a.txt", "one\nthree\nfour\n"))
    assert silent(sh(repo, "git commit -qam c3"))   # nothing lost
    assert silent(sh(repo, "true"))


def test_work_thrown_away_is_told_with_its_pre_image(repo):
    edit(repo, "b.txt", "two\nmine\n")
    code, out, _ = sh(repo, "git checkout -- b.txt")
    ctx = out["hookSpecificOutput"]["additionalContext"]
    assert code == 0 and "decision" not in out and "b.txt" in ctx
    pre = ctx.split("pre-image: ")[1].split()[0]
    assert Path(pre).read_text() == "two\nmine\n"
    edit(repo, "new.txt", "untracked\n")
    code, out, _ = sh(repo, "rm new.txt")
    assert "new.txt" in out["hookSpecificOutput"]["additionalContext"] and "decision" not in out


def test_only_the_blocked_change_undone_passes_and_only_once(repo):
    """Security review: a remembered restore is used once and only to undo what was blocked."""
    edit(repo, "c.txt", "X")
    assert blocked(sh(repo, "printf Y > c.txt"), "c.txt")   # X -> Y blocked: its undo is Y -> X
    assert blocked(sh(repo, "printf Z > c.txt"), "c.txt")   # not the undo: blocked, the old one gone
    assert silent(sh(repo, "printf Y > c.txt"))             # Z -> Y undoes the last block
    assert blocked(sh(repo, "printf Z > c.txt"), "c.txt")   # used once: Y -> Z is a write again
    assert blocked(sh(repo, "printf X > c.txt"), "c.txt")   # the first block's undo is long gone
    assert blocked(sh(repo, "printf V > c.txt"), "c.txt")   # X -> V blocked: its undo is V -> X
    edit(repo, "c.txt", "W")                                # fixed through the tool instead
    assert blocked(sh(repo, "printf X > c.txt"), "c.txt")   # so W -> X is a new write
    assert silent(edit(repo, "c.txt", "W"))
    assert blocked(sh(repo, "printf P > c.txt"), "c.txt")   # W -> P blocked: its undo is P -> W
    assert silent(sh(repo, "printf W > c.txt"))             # undone: used
    # P comes back committed (as HEAD has it: absorbed, unjudged), then W again: a new write
    sh(repo, "printf P > c.txt && git add c.txt && git commit -qm p")
    assert blocked(sh(repo, "printf W > c.txt"), "c.txt")


def test_each_change_is_reported_once(repo):
    assert blocked(sh(repo, "printf x > b.txt"), "b.txt")
    assert silent(sh(repo, "true"))


def test_the_guards_own_wiring_is_guarded(repo):
    assert blocked(sh(repo, "printf '{\"hooks\":{}}' > .claude/settings.local.json"),
                   ".claude/settings.local.json")
    assert blocked(sh(repo, "printf x > .claude/hooks/new.sh"), ".claude/hooks/new.sh")


def test_a_write_from_another_checkout_cwd_is_seen(repo, tmp_path):
    other = tmp_path / "wt"
    _git(repo, "worktree", "add", "-q", "--detach", str(other))
    hook(repo, "SessionStart", source="startup", cwd=other)
    subprocess.run(["bash", "-c", "printf x > b.txt"], cwd=other, check=True)
    assert blocked(hook(repo, "PostToolUse", "Bash", cwd=other, tool_input={"command": "x"}),
                   "b.txt")


def test_stop_reports_and_never_loops(repo):
    (repo / "b.txt").write_text("background\n")   # a background job's write, after the last call
    assert blocked(hook(repo, "Stop"), "b.txt")
    (repo / "a.txt").write_text("again\n")
    code, out, _ = hook(repo, "Stop", stop_hook_active=True)
    assert code == 0 and "decision" not in out and "a.txt" in out["systemMessage"]


def test_no_state_yet_is_silent_and_a_new_session_starts_clean(repo):
    (repo / "b.txt").write_text("the user, between sessions\n")
    assert silent(hook(repo, "SessionStart", source="resume"))
    assert silent(sh(repo, "true"))


def test_a_dead_hooks_lock_is_taken_over(repo):
    gitdir = Path(_git(repo, "rev-parse", "--absolute-git-dir").strip())
    lock = gitdir / "aai-shell" / "lock"
    lock.mkdir(parents=True, exist_ok=True)
    (lock / "owner").write_text(f"999999 {time.time()}")   # a pid that is not running
    assert blocked(sh(repo, "printf x > b.txt"), "b.txt")


def test_hooks_at_once_keep_the_state_whole(repo):
    payload = json.dumps({"hook_event_name": "PostToolUse", "tool_name": "Bash", "cwd": str(repo),
                          "tool_input": {"command": "true"}})
    procs = [subprocess.Popen([sys.executable, str(HOOK)], stdin=subprocess.PIPE, text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              env={**os.environ, "CLAUDE_PROJECT_DIR": str(repo)})
             for _ in range(6)]
    for p in procs:
        p.communicate(payload, timeout=30)
    assert all(p.returncode == 0 for p in procs)
    assert silent(sh(repo, "true"))   # the state file still reads


def test_no_git_is_said_to_the_model(repo):
    code, _, err = hook(repo, "PostToolUse", "Bash", env={"PATH": "/nonexistent"},
                        tool_input={"command": "x"})
    assert code == 2 and "git" in err
