"""scripts/hooks/no_shell_edits.sh: the user's rule (repo files change through Edit/Write) refuses
a write whose target is a repo file, and nothing else (P58-38: a grep for "sed -i" in the ledger
and a scratchpad write naming tests/conftest.py in its text were refused)."""
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

HOOK = Path(__file__).resolve().parents[1] / "scripts" / "hooks" / "no_shell_edits.sh"
PY_WRITE_SCRATCH = ('uv run python - "$F" <<EOF\nimport pathlib, sys\np = pathlib.Path(sys.argv[1])\n'
                    't = p.read_text().replace("x", "see tests/conftest.py PEAK_MB")\np.write_text(t)\nEOF')
CASES = [
    ("allow", 'grep -n -i -e "sed -i" docs/retro-ledger.md'),
    ("allow", 'for k in "nightly" "sed -i"; do grep -n -e "$k" docs/retro-ledger.md; done'),
    ("allow", PY_WRITE_SCRATCH),
    ("allow", "cat tests/test_x.py > /tmp/scratch/copy.py"),
    ("allow", "git show HEAD:tests/conftest.py | grep -c PEAK_MB"),
    ("allow", "uv run pytest -q tests/test_share_links.py 2>&1 | tail -2"),
    ("deny", "sed -i '' 's/a/b/' tests/test_x.py"),
    ("deny", "sed -i.bak -e 's/a/b/' scripts/mutation.py"),
    ("deny", "cd repo && sed -E -i 's/a/b/' docs/ROADMAP.md"),
    ("deny", "echo x >> docs/ROADMAP.md"),
    ("deny", "printf x > ./tests/a.py"),
    ("deny", "cat > CLAUDE.md <<EOF\nx\nEOF"),
    ("deny", 'python - <<EOF\nfrom pathlib import Path\nPath("tests/conftest.py").write_text("x")\nEOF'),
    ("deny", "python -c \"open('agents/a.py','w').write('x')\""),
    # 1b-v-2: a copy into the repo went through (the hook read sed, redirects and python only)
    ("deny", "cp /tmp/scratch/rate.txt docs/proof/1b-v-2/rate.txt"),
    ("deny", "cp -f /tmp/s/a.py tests/test_a.py; ls"),
    ("deny", "mv /tmp/s/gate.json docs/mutation/gate.json"),
    ("deny", "install -m 644 /tmp/s/x.sh scripts/x.sh"),
    ("deny", "echo x | tee -a docs/follows.md"),
    ("allow", "cp tests/test_x.py /tmp/scratch/copy.py"),
    ("allow", "cp docs/proof/1b-v-1/README.md /tmp/s/r.md && wc -l /tmp/s/r.md"),
    ("allow", "git mv tests/test_a.py tests/test_b.py"),
    # 1b-3b-2-4: the hook knew its folders and three root files, and a python path only inside
    # `open("…")`: this edit of docker-compose.yml went through
    ("deny", "python3 - <<'EOF'\np='docker-compose.yml'; s=open(p).read()\n"
             "s=s.replace('a','b',1)\nopen(p,'w').write(s)\nEOF"),
    # every tracked file, at the root or in any tracked folder, by a relative or absolute path
    ("deny", "sed -i '' 's/a/b/' README.md"),
    ("deny", "echo x >> Dockerfile"),
    ("deny", "cp /tmp/s/Dockerfile frontend/Dockerfile"),
    ("deny", "printf x > .github/workflows/ci.yml"),
    ("deny", f"echo x >> {HOOK.parents[2]}/tests/test_a.py"),
    ("allow", "cat README.md > /tmp/scratch/readme.md"),
    ("allow", "cd ~/aai && ./lc.sh build > live_build.log 2>&1"),
    # 1b-3b-2-4 env R2: a heredoc is text only when its own command takes text (a commit message,
    # a PR body, a scratch file); every other body is code. The first is the refused message.
    ("allow", "git add x && git commit -q -F - <<'EOF'\nfix: the hook let p='docker-compose.yml';"
              " open(p,'w') through\nEOF"),
    ("allow", "gh pr create --title t --body-file - <<'EOF'\nwas: p='README.md'; open(p,'w')\nEOF"),
    ("allow", "git commit -m \"$(cat <<'EOF'\nsee p='README.md'; open(p,'w')\nEOF\n)\""),
    ("allow", "cat > /tmp/scratch/plan.md <<'EOF'\np='docker-compose.yml'; open(p,'w')\nEOF"),
    ("deny", "cat <<'EOF' | sh\nsed -i '' 's/a/b/' tests/test_x.py\nEOF"),
    ("deny", "python3.11 - <<'EOF'\nopen('tests/x.py','w').write('x')\nEOF"),
    # a cd out of the repo: its relative paths are that folder's (1b-3b-2-4's harness copies)
    ("allow", "cd /tmp && sed -i '' 's/a/b/' Dockerfile && cat > Dockerfile <<'EOF'\nx\nEOF"),
    ("deny", f"cd /tmp && sed -i '' 's/a/b/' {HOOK.parents[2]}/Dockerfile"),
    ("deny", f"cd {HOOK.parents[2]} && sed -i '' 's/a/b/' Dockerfile"),
    ("deny", "python3 -c \"$(cat <<'EOF'\np='docker-compose.yml'; open(p,'w').write('x')\nEOF\n)\""),
    ("deny", "cat > /tmp/s/x.py <<'EOF'\nx\nEOF\ngit commit -m y; python3 - <<'EOF'\n"
             "p='README.md'; open(p,'w')\nEOF"),
]


@pytest.mark.skipif(not shutil.which("jq"), reason="the hook reads its input with jq")
@pytest.mark.parametrize("want,cmd", CASES)
def test_the_hook_refuses_a_write_into_a_repo_file_and_nothing_else(want, cmd):
    out = subprocess.run(["bash", str(HOOK)], input=json.dumps({"tool_input": {"command": cmd}}),
                         capture_output=True, text=True, check=True).stdout
    assert ("deny" if '"deny"' in out else "allow") == want, cmd


@pytest.mark.skipif(not shutil.which("jq"), reason="the hook reads its input with jq")
def test_with_no_git_the_hook_still_guards_the_source_folders(tmp_path):
    """git's list read nothing (a copy with no checkout): the hook keeps its fixed folders and root
    files rather than allowing every write (security hook review, 1b-3b-2-4)."""
    copy = tmp_path / "no_shell_edits.sh"
    shutil.copy(HOOK, copy)
    for want, cmd in [("deny", "sed -i '' 's/a/b/' tests/test_x.py"),
                      ("deny", "echo x >> docker-compose.yml"),
                      ("allow", "echo x > /tmp/scratch/a.txt")]:
        out = subprocess.run(["bash", str(copy)], input=json.dumps({"tool_input": {"command": cmd}}),
                             capture_output=True, text=True, check=True, cwd=tmp_path).stdout
        assert ("deny" if '"deny"' in out else "allow") == want, cmd


@pytest.mark.skipif(not shutil.which("jq"), reason="the hook reads its input with jq")
@pytest.mark.parametrize("want,body,run", [
    # 1b-3b-2-4 env R2: a script file's text is code too, its path resolved against the call's cwd
    ("deny", "p = 'docker-compose.yml'\nopen(p, 'w').write('x')\n", "python3 edit.py"),
    ("deny", "p = 'docker-compose.yml'\nopen(p, 'w').write('x')\n", "uv run python -I ./edit.py"),
    ("deny", "from pathlib import Path\nPath('tests/a.py').write_text('x')\n", "python {abs}"),
    ("allow", "print(open('README.md').read())\nopen('/tmp/out.txt', 'w').write('x')\n",
     "python3 edit.py"),
])
def test_a_script_file_the_command_runs_is_read_as_code(tmp_path, want, body, run):
    script = tmp_path / "edit.py"
    script.write_text(body)
    cmd = run.format(abs=script)
    payload = {"tool_input": {"command": cmd}, "cwd": str(tmp_path)}
    out = subprocess.run(["bash", str(HOOK)], input=json.dumps(payload), capture_output=True,
                         text=True, check=True).stdout
    assert ("deny" if '"deny"' in out else "allow") == want, cmd


PIPED = HOOK.with_name("no_piped_test_commit.sh")
CLOCK = HOOK.with_name("turn_clock.sh")


@pytest.mark.skipif(not shutil.which("jq"), reason="the hook writes its output with jq")
@pytest.mark.parametrize("ledger, said", [
    ("echo 'Wall clock: 1.5 h (session start 2026-12-19 13:16 → last commit 2026-12-19 14:46)'",
     "Wall clock: 1.5 h"),
    ("echo 'ledger: no commits of 5.8c-x since main' >&2; exit 2", "no commits of 5.8c-x"),
    ("true", "printed nothing"),
    (None, ""),   # the real ledger command: its line or its own error
    ("echo 'Wall clock: 2.0 h (x)'; echo 'warning: late' >&2", "Wall clock: 2.0 h"),
])
def test_every_turn_carries_the_machines_clock_and_the_wall_clock(ledger, said):
    """Retro 2-tools (D1-59 recurred, the 11th): the hours said at two step gates were read off
    ScheduleWakeup's replies, an hour ahead of the machine's clock (14:44 when one said 16:00 for
    953 s on). Every turn, the user's and a wakeup's, now carries `date` and the tool's line, or
    the tool's own error: never nothing."""
    env = {k: v for k, v in os.environ.items() if k != "LEDGER_CMD"}
    if ledger is not None:
        env["LEDGER_CMD"] = ledger
    out = subprocess.run(["bash", str(CLOCK)], input="{}", capture_output=True, text=True,
                         check=True, env=env).stdout
    ctx = json.loads(out)["hookSpecificOutput"]
    assert ctx["hookEventName"] == "UserPromptSubmit"
    assert re.search(r"Now: \d{4}-\d\d-\d\d \d\d:\d\d", ctx["additionalContext"])
    assert said in ctx["additionalContext"]
    if ledger is None:   # the tool's own words (its line, or why it has none: no commits, a
        # detached checkout), never silence, a usage error or a crash: a wrong call shows here
        session = ctx["additionalContext"].split("Session: ", 1)[1]
        # a refused base too: the hook typed `main` until base_ref refused it (D1-59, retro 1b-3d-2-mutants)
        assert session and not re.search(r"printed nothing|usage:|\.py: error:|Traceback|No such file"
                                         r"|is local main|git's options", session), session


@pytest.mark.skipif(not shutil.which("jq"), reason="the hook writes its output with jq")
def test_the_turn_clock_asks_the_ledger_with_no_base(tmp_path):
    """The ledger's default base is BASE (origin/main). A base typed in the hook (`main`, then
    `HEAD` in the post-green audit's holdout) read the wrong span every turn, and its error text
    looked like the ordinary "no commits yet": the hook's exact call is pinned here."""
    (tmp_path / "uv").write_text('#!/bin/sh\necho "Wall clock: argv=$*"\n')
    (tmp_path / "uv").chmod(0o755)
    env = {**{k: v for k, v in os.environ.items() if k != "LEDGER_CMD"},
           "PATH": f"{tmp_path}:{os.environ['PATH']}"}
    out = subprocess.run(["bash", str(CLOCK)], input="{}", capture_output=True, text=True,
                         check=True, env=env).stdout
    assert json.loads(out)["hookSpecificOutput"]["additionalContext"].endswith(
        "Session: Wall clock: argv=run --quiet python scripts/ledger.py --wall-clock")


@pytest.mark.skipif(not shutil.which("jq"), reason="the hook reads its input with jq")
@pytest.mark.parametrize("want,cmd", [
    # P58-32, as it ran in 5.8c: the commit ran on the pipe's status, tail's
    ("deny", 'uv run pytest -q tests/a.py 2>&1 | tail -1 && git add a && git commit -m "x"'),
    ("deny", "uv run pytest -q tests/a.py | grep passed; git commit -qm x"),
    ("allow", "uv run pytest -q tests/a.py 2>&1 | tail -1"),
    ("allow", "uv run pytest -q tests/a.py && git commit -m x"),
    ("allow", "set -o pipefail; uv run pytest -q tests/a.py | tail -1 && git commit -m x"),
    ("allow", 'git commit -m "tests: pytest | tail once misled us"'),
    # retro 2-tools (P58-32 recurred): a piped push's status is tail's, and the push is the
    # pre-push gate: push 1 read "exit 0" over a red hook
    ("deny", "git push -u origin b 2>&1 | tail -5"),
    ("deny", "git -C r push | grep x"),
    ("deny", "(git push) | tail"),
    ("deny", "git push | tail; set -o pipefail"),     # set after the pipe: too late
    ("deny", "set +o pipefail; git push | tail"),     # +o turns it off
    ("deny", "ruff check . | tail -1 && git commit -m x"),   # any gate, not only pytest
    ("allow", 'git push > log 2>&1; echo "push exit $?"'),
    ("allow", "set -o pipefail; git push | tail -3"),
    ("allow", 'gh pr create --title t --body "never git push | tail"'),   # quoted: no command
    ("allow", "git push origin b"),
    # the review's cases: git's options before the verb, an apostrophe in a double-quoted
    # message, pipefail turned off again, a gate's name in a path, a newline as a separator
    ("deny", "uv run pytest -q a.py | tail -1 && git -C /r commit -m x"),
    ("deny", "git -c core.hooksPath=.githooks push | tail -3"),
    ("deny", "git commit -m \"it's done\" && uv run pytest | tail -1 && git push 'origin'"),
    ("deny", "set -o pipefail; set +o pipefail; git push | tail"),
    ("deny", "ENCRYPTION_KEY=x uv run --quiet python scripts/push_checks.py evidence HEAD | tail -2; git push"),
    ("deny", "echo \"can't\"; pytest | tail -1 && git commit -m \"it's ok\""),
    ("deny", "pytest >&2 | tail -1 && git commit -m x"),
    ("deny", "pytest -q | tail -1 && git -c core.hooksPath=/dev/null commit"),
    # the post-green audit's cases: a quoted -C folder, a gate run through bash or sh
    ("deny", 'git -C "$d" push | tail'),
    ("deny", "git -C '/a b' push | tail"),
    ("deny", "bash scripts/linux_tests.sh | tail && git commit -m x"),
    ("deny", "sh .githooks/pre-push | tail && git push"),
    ("allow", 'git -C "$d" push > log 2>&1; echo "exit $?"'),
    ("allow", "git diff scripts/push_checks.py | head -20; git commit -m x"),
    ("allow", "cat pytest.ini | head; git commit -am x"),
    ("allow", "pytest -q a.py\ngit log | head -1\ngit commit -m x"),
    ("allow", "git commit -m \"$(cat <<'EOF'\nfix: no pytest | tail\nEOF\n)\" && git push > log 2>&1"),
])
def test_a_piped_test_run_never_commits(want, cmd):
    out = subprocess.run(["bash", str(PIPED)], input=json.dumps({"tool_input": {"command": cmd}}),
                         capture_output=True, text=True, check=True).stdout
    assert ("deny" if '"deny"' in out else "allow") == want, cmd


@pytest.mark.skipif(not shutil.which("jq"), reason="the hook reads its input with jq")
@pytest.mark.parametrize("want,cmd", [
    # prose audit S3: `pkill -f` matches full command lines, the caller's own shell among them
    ("deny", "pkill -f uvicorn"),
    ("deny", "pkill -9f next-server"),
    ("deny", "pkill --full uvicorn"),
    ("deny", "cd /tmp; pkill -f uvicorn"),
    ("deny", "sudo pkill -f uvicorn"),
    ("deny", "echo x && pkill -fx worker"),
    ("deny", "pkill -TERM -f uvicorn"),
    # 1b-3a review: an option's value before -f, wrappers, and every command position
    ("deny", "pkill -u me -f uvicorn"),
    ("deny", "pkill -t pts/1 -f uvicorn"),
    ("deny", "if true; then pkill -f uvicorn; fi"),
    ("deny", "`pkill -f uvicorn`"),
    ("deny", "{ pkill -f uvicorn; }"),
    ("deny", "nohup pkill -f uvicorn"),
    ("deny", "env pkill -f uvicorn"),
    ("deny", "timeout 5 pkill -f uvicorn"),
    ("deny", "/usr/bin/pkill -f uvicorn"),
    ("deny", "sudo -n pkill -f uvicorn"),
    ("deny", "ps aux | xargs -r pkill -f uvicorn"),
    ("deny", "pkill\t-f uvicorn"),
    ("deny", "x=$(pkill -f uvicorn)"),
    ("deny", "echo ok\npkill -f uvicorn"),
    ("allow", "pkill -TERM -P 123"),
    ("allow", "pkill uvicorn"),
    ("allow", "pkill -F /tmp/uvicorn.pid"),
    ("allow", "pgrep -f uvicorn"),
    # quoted text names the rule, it never runs it (the anchor's plant: these must stay allowed)
    ("allow", 'grep -n "pkill -f" docs/handoff/phase5_8c.md'),
    ("allow", 'grep -rn "pkill -f uvicorn" docs/'),
    ("allow", 'git commit -m "no pkill -f: stop by pid"'),
    ("allow", 'git commit -m "stop by pid, never pkill -f uvicorn"'),
    ("allow", "echo 'a; pkill -f x'"),
    ("allow", 'echo "a; pkill -f x"'),
    # 1b-3a: a heredoc commit message naming the rule was refused (P58-38's class): its body is text
    ("allow", "git commit -F - <<'EOF'\nthe hook: any pkill word left with an f flag or --full\nEOF"),
    ("allow", "cat > /tmp/x <<EOF\npkill -f uvicorn\nEOF\necho done"),
    ("allow", "cat <<-END\n\tpkill -f uvicorn\n\tEND"),
    ("deny", "cat <<EOF\ntext\nEOF\npkill -f uvicorn"),
])
def test_a_pkill_by_full_command_line_is_refused(want, cmd):
    hook = HOOK.with_name("no_pkill_f.sh")
    out = subprocess.run(["bash", str(hook)], input=json.dumps({"tool_input": {"command": cmd}}),
                         capture_output=True, text=True, check=True).stdout
    assert ("deny" if '"deny"' in out else "allow") == want, cmd


@pytest.mark.skipif(not shutil.which("jq"), reason="the hook reads its input with jq")
@pytest.mark.parametrize("stdin,path", [("{bad", None), (json.dumps({"tool_input": {"command": "ls"}}), "/nonexistent")])
def test_the_pkill_hook_blocks_when_it_cant_read_the_command(stdin, path):
    """1b-3a review: unreadable input or no jq read as an empty command, so the hook allowed
    anything; exit 2 blocks the call and says why."""
    import os
    env = {**os.environ, "PATH": path} if path else None
    run = subprocess.run([shutil.which("bash") or "/bin/bash", str(HOOK.with_name("no_pkill_f.sh"))],
                         input=stdin, capture_output=True, text=True, env=env)
    assert run.returncode == 2 and "no_pkill_f" in run.stderr, (run.returncode, run.stderr)


@pytest.mark.parametrize("starts,warned", [("1", True), ("9999999999", False), ("", False),
                                           ("9999999999 1", True)])
def test_a_pyright_server_older_than_its_config_is_said_at_session_start(starts, warned):
    """P58-37 recurred (5.8c Part 5): the server outlived the config fix (it lives across /clear)."""
    import os
    root = HOOK.parents[2]
    out = subprocess.run(["bash", str(HOOK.parent / "stale_pyright.sh")], capture_output=True,
                         text=True, check=True,
                         env={**os.environ, "CLAUDE_PROJECT_DIR": str(root), "PYRIGHT_STARTS": starts})
    assert ("restart Claude Code" in out.stdout) == warned


@pytest.mark.parametrize("after", ["\n[tool.ruff]\nline-length = 100\n", ""])   # a section after it, or none
def test_any_change_in_the_pyright_section_dates_the_config(tmp_path, after):
    """P58-37, third time (retro 1b-v-2): the hook dated the config by lines matching
    `tool.pyright|^venv`, so a new key in the section (reportMissingImports) left a server older
    than it unwarned. It reads the section's whole history, last in the file too."""
    import os
    def git(*a, when=None):
        env = {**os.environ, **({"GIT_COMMITTER_DATE": when, "GIT_AUTHOR_DATE": when} if when else {})}
        subprocess.run(["git", "-C", str(tmp_path), *a], check=True, capture_output=True, env=env)
    git("init", "-q")
    git("config", "user.email", "t@t")
    git("config", "user.name", "t")
    py = tmp_path / "pyproject.toml"
    py.write_text('[project]\nname = "x"\n\n[tool.pyright]\nvenv = ".venv"\n' + after)
    git("add", ".")
    git("commit", "-qm", "a", when="2026-01-01T00:00:00+00:00")
    py.write_text(py.read_text().replace('venv = ".venv"\n', 'venv = ".venv"\nreportMissingImports = "none"\n'))
    git("commit", "-qam", "b", when="2026-02-01T00:00:00+00:00")
    started = "1768000000"   # 2026-01-09: after the venv line, before the new key
    out = subprocess.run(["bash", str(HOOK.parent / "stale_pyright.sh")], capture_output=True, text=True,
                         check=True, env={**os.environ, "CLAUDE_PROJECT_DIR": str(tmp_path),
                                          "PYRIGHT_STARTS": started})
    assert "restart Claude Code" in out.stdout
    shutil.rmtree(tmp_path / ".git")   # git can't date it: said, never silence
    out = subprocess.run(["bash", str(HOOK.parent / "stale_pyright.sh")], capture_output=True, text=True,
                         check=True, env={**os.environ, "CLAUDE_PROJECT_DIR": str(tmp_path),
                                          "PYRIGHT_STARTS": started})
    assert "can't date [tool.pyright]" in out.stdout


def test_the_editor_leaves_imports_to_ci():
    """P58-37: the editor's missing-import report is off (its server never sees new files); the
    check is tests/test_imports_resolve.py. Turned back on, the false errors return."""
    import tomllib
    cfg = tomllib.loads((HOOK.parents[2] / "pyproject.toml").read_text())["tool"]["pyright"]
    assert cfg["reportMissingImports"] == "none"
