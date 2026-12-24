"""The pre-push hook's decisions (scripts/push_checks.py) and that the hook calls them. Retro 5.8c
Part 6a: a golden re-pin pushed without Playwright (CI found stale tiles and a tile's wrong
currency note); a red $0 eval named no case."""
import json
import re
import subprocess
from pathlib import Path

import pytest

import yaml

from scripts.push_checks import CI_STEPS, ci_step, failed, needs_e2e

ROOT = Path(__file__).resolve().parents[1]


def test_the_tests_that_read_git_run_in_a_detached_worktree_before_a_push():
    """Retro 1b-3b-2-3 (P58-81's class, twice): tests reading git passed in the checkout and failed
    in mutation.py's `--detach` worktree (an unmerged branch read as 'HEAD'), found only by AWS
    records' preflights, ~50 min each. The hook runs them in that tree shape first (~1 min)."""
    from scripts.push_checks import git_readers
    got = git_readers(ROOT)
    assert {"tests/test_wall_clock.py", "tests/test_plan_steps.py",   # the two strikes' files
            "tests/test_imports_resolve.py"} <= set(got)
    assert "tests/test_spell.py" not in got and got == sorted(got)
    assert "scripts/push_checks.py detached" in (ROOT / ".githooks/pre-push").read_text()


def test_a_git_reader_is_found_however_it_quotes_git_and_none_found_is_refused(tmp_path, capsys,
                                                                             monkeypatch):
    """The branch's review: the pattern read only `["git"` (double quotes); an empty list would
    hand pytest no paths, so the hook ran the whole suite on every push, unseen; and the list
    came from the working tree (an untracked test file, never pushed, failed the push in HEAD's
    worktree): it is read in the worktree."""
    import scripts.push_checks as pc
    from scripts.push_checks import detached, git_readers
    (tests := tmp_path / "tests").mkdir()
    (tests / "test_a.py").write_text("subprocess.run(['git', 'log'])\n")
    (tests / "test_b.py").write_text('run(("git", "status"))\n')
    (tests / "test_c.py").write_text("def test_c():\n    assert 'digit' in 'a digit'\n")
    assert git_readers(tmp_path) == ["tests/test_a.py", "tests/test_b.py"]
    seen = []
    monkeypatch.setattr(pc, "git_readers", lambda root: seen.append(root) or [])
    assert detached() == 2 and "no test reads git" in capsys.readouterr().out
    assert seen and seen[0] != ROOT   # read in HEAD's worktree, not this checkout


def test_the_git_readers_run_again_as_a_records_preflight_runs_them(tmp_path, monkeypatch, capsys):
    """PR #73 (P58-81's sixth): a git reader green in the detached worktree was red in mutmut's
    copy, where the record's preflight runs it; the push never ran that tree."""
    from contextlib import contextmanager

    import scripts.mutation as m
    import scripts.push_checks as pc
    wt, tree = tmp_path / "wt", tmp_path / "wt/.preflight"
    wt.mkdir()
    (wt / "pyproject.toml").write_text("[tool.mutmut]\n[tool.pytest.ini_options]\n")

    @contextmanager
    def fake(where):
        yield where
    monkeypatch.setattr(m, "worktree", lambda: fake(wt))
    monkeypatch.setattr(m, "mutmut_tree", lambda w: fake(tree) if w == wt else None)
    monkeypatch.setattr(m, "copied", lambda w: ["docs/", "scripts/"])
    monkeypatch.setattr(pc, "git_readers", lambda root: ["tests/test_a.py", "tests/test_push_checks.py"])
    codes, seen = iter([0, 0, 3]), []
    monkeypatch.setattr(pc.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, next(codes)))
    for red, want, says in ((None, 0, ""), ("FAILED tests/test_a.py::t", 1,
                            "pre-push: git readers red in mutmut's tree (P58-81):\nFAILED tests/test_a.py::t\n")):
        monkeypatch.setattr(m, "preflight", lambda t, cwd, w, red=red: seen.append((t, cwd, w)) or red)
        assert pc.detached() == want
        assert capsys.readouterr().out == says   # a green copy says nothing
    assert seen == [(["tests/test_a.py"], tree, wt)] * 2   # the source guards out, in the copy
    assert 'also_copy = ["docs/", "scripts/"]' in (wt / "pyproject.toml").read_text()
    monkeypatch.setattr(m, "preflight", lambda *a: None)
    assert pc.detached() == 3   # the detached run's red is still the exit


def _ci_steps() -> list[str]:
    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    return [(s.get("uses") or "").split("@")[0] or s["run"].strip()
            for job in jobs.values() for s in job["steps"]]


def test_the_hooks_secret_scan_never_scans_nothing_and_runs_cis_version():
    """PR #40 review (P58-33's class again): the scan's range `$(git merge-base …)..HEAD` sat
    inside an argument, so a failed merge-base (no origin/main) became `..HEAD`: 0 commits
    scanned, "no leaks"; and any local gitleaks ran while CI pins one. The base is its own
    assignment (set -e stops there), the local version must be CI's pin (read from ci.yml),
    and a push of anything but the checked-out commit is refused (every check reads HEAD)."""
    from scripts.push_checks import gitleaks_pin, gitleaks_refusal
    hook = (ROOT / ".githooks/pre-push").read_text()
    code = [ln for ln in hook.splitlines() if not ln.lstrip().startswith("#")]
    assert 'base=$(git merge-base HEAD origin/main)' in code
    assert [ln for ln in code if "$(git merge-base" in ln and not ln.startswith("base=")] == []
    assert 'gitleaks git --log-opts="$base..HEAD"' in hook
    assert "scripts/push_checks.py gitleaks" in hook and "push the checked-out branch" in hook
    pin = gitleaks_pin((ROOT / ".github/workflows/ci.yml").read_text())
    assert pin == "8.30.1"
    assert gitleaks_refusal("8.30.1", pin) is None
    assert gitleaks_refusal("v8.30.1", pin) is None   # `gitleaks version` may print a v
    assert "CI pins gitleaks 8.30.1" in (gitleaks_refusal("8.31.0", pin) or "")   # None would fail


def test_the_push_guard_lets_the_checked_out_commit_and_its_tags_through_and_nothing_else(tmp_path):
    """PR #40 review round 2: the guard was proved only by its text, and it refused every tag
    push (an annotated tag's sha is the tag's own, never HEAD's), the v0.1 release among them. The
    guard block of the real hook, run in a scratch repo with git's own stdin shape."""
    hook = (ROOT / ".githooks/pre-push").read_text()
    start = hook.index("head=$(git rev-parse HEAD)")
    guard = hook[start:hook.index("\ndone\n", start) + 6]   # the loop's own closing line

    def git(*a):
        return subprocess.run(["git", "-C", str(tmp_path), *a], capture_output=True, text=True,
                              check=True).stdout.strip()
    git("init", "-q")
    git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "a")
    other = git("rev-parse", "HEAD")
    git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "b")
    head = git("rev-parse", "HEAD")
    git("-c", "user.email=t@t", "-c", "user.name=t", "tag", "-a", "v0.1.0", "-m", "v0.1.0")
    tag = git("rev-parse", "v0.1.0")
    zero = "0" * 40

    def run(stdin):
        return subprocess.run(["bash", "-c", f"set -euo pipefail\n{guard}"], cwd=tmp_path,
                              input=stdin, capture_output=True, text=True)
    assert tag != head
    assert run(f"refs/heads/main {head} refs/heads/main {zero}\n").returncode == 0
    assert run(f"refs/tags/v0.1.0 {tag} refs/tags/v0.1.0 {zero}\n").returncode == 0
    assert run(f"refs/heads/main {head} refs/heads/main {zero}\n"
               f"refs/tags/v0.1.0 {tag} refs/tags/v0.1.0 {zero}\n").returncode == 0   # --follow-tags
    assert run(f"(delete) {zero} refs/heads/old {other}\n").returncode == 0
    refused = run(f"refs/heads/other {other} refs/heads/other {zero}\n")
    assert refused.returncode == 1 and "push the checked-out branch" in refused.stdout
    # review round 3: a tag on an older commit sends a commit no check read
    git("-c", "user.email=t@t", "-c", "user.name=t", "tag", "-a", "old", other, "-m", "old")
    old = run(f"refs/tags/old {git('rev-parse', 'old')} refs/tags/old {zero}\n")
    assert old.returncode == 1 and "push the checked-out branch" in old.stdout


def test_the_hooks_base_is_main_as_github_has_it_and_no_network_stops_the_push(tmp_path):
    """1b-v-1's carried limit: the hook read the local origin/main, so after main moved on (and a
    branch merged it by another road) the base was an older main and main's own changes read as
    the branch's. The real hook's block from its fetch to `base=`, in scratch repos."""
    hook = (ROOT / ".githooks/pre-push").read_text()
    start = hook.index("if ! git fetch -q origin ")
    end = hook.index("base=$(git merge-base HEAD origin/main)\n", start)
    block = hook[start:end] + 'base=$(git merge-base HEAD origin/main)\necho "$base"\n'
    who = ["-c", "user.email=t@t", "-c", "user.name=t"]

    def git(cwd, *a):
        return subprocess.run(["git", "-C", str(cwd), *a], capture_output=True, text=True,
                              check=True).stdout.strip()
    origin, mine, other = tmp_path / "origin.git", tmp_path / "mine", tmp_path / "other"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    git(tmp_path, "clone", "-q", str(origin), str(mine))
    git(mine, *who, "commit", "-q", "--allow-empty", "-m", "a")
    git(mine, "push", "-q", "origin", "HEAD:main")
    git(tmp_path, "clone", "-q", str(origin), str(other))
    git(other, *who, "commit", "-q", "--allow-empty", "-m", "b")   # main moves on
    git(other, "push", "-q", "origin", "HEAD:main")
    new_main = git(other, "rev-parse", "HEAD")
    git(mine, "config", "remote.origin.fetch", "+refs/heads/work:refs/remotes/origin/work")   # a narrow clone
    git(mine, "switch", "-q", "-c", "work")
    git(mine, "fetch", "-q", str(origin), "main")                  # FETCH_HEAD only: origin/main stale
    git(mine, *who, "merge", "-q", "--no-edit", "FETCH_HEAD")
    git(mine, *who, "commit", "-q", "--allow-empty", "-m", "work")
    assert git(mine, "merge-base", "HEAD", "origin/main") != new_main   # what the old hook read

    def run():
        return subprocess.run(["bash", "-c", f"set -euo pipefail\n{block}"], cwd=mine,
                              capture_output=True, text=True)
    got = run()
    assert got.returncode == 0 and got.stdout.strip() == new_main, got.stderr
    git(mine, "remote", "set-url", "origin", str(tmp_path / "gone.git"))
    offline = run()
    assert offline.returncode == 1 and "can't fetch origin/main (git's error above)" in offline.stdout
    assert "gone.git" in offline.stderr   # git's own reason, kept


@pytest.mark.parametrize("out, rc, answer", [
    ("yes", 0, "yes"), ("no", 0, "no"),
    ("warning: x\\nyes", 0, None),   # anything but a bare yes/no stops the push (round 3)
    ("", 1, None),                   # a crash stops it, never reads as "no"
])
def test_the_hooks_e2e_answer_is_yes_or_no_or_the_push_stops(out, rc, answer):
    """Review round 3: the hook ran Playwright only on an exact "yes", so any other output (a
    warning, a second line) skipped it; and the crash path was proved only by its text. The
    real block of the hook, with `uv` stubbed."""
    hook = (ROOT / ".githooks/pre-push").read_text()
    start = hook.index("e2e=$(uv run python scripts/push_checks.py e2e")
    block = hook[start:hook.index("\nesac\n", start) + 6]
    script = (f"set -euo pipefail\nbase=x\nuv() {{ printf '%b' \"{out}\"; return {rc}; }}\n"
              f"{block}\necho \"ANSWER=$e2e\"\n")
    got = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    if answer is None:
        assert got.returncode != 0 and "ANSWER=" not in got.stdout
    else:
        assert got.returncode == 0 and f"ANSWER={answer}" in got.stdout


def test_the_hook_reads_the_e2e_and_gitleaks_answers_and_a_crash_stops_it(monkeypatch, capsys):
    """PR #40 review round 2: `if … || push_checks.py e2e` read a crash (exit 1) as "no Playwright
    needed"; now the answer is printed and captured as its own assignment (set -e stops on a
    crash). And main's gitleaks branch, wired end to end."""
    import scripts.push_checks as pc
    out = {"diff": "agents/x.py\n", "version": "v8.30.1\n"}

    def run(cmd, **kw):
        text = out["version"] if cmd[0] == "gitleaks" else out["diff"]
        return subprocess.CompletedProcess(cmd, 0, text, "")
    monkeypatch.setattr(pc.subprocess, "run", run)
    assert pc.main(["e2e", "abc"]) == 0 and capsys.readouterr().out.strip() == "yes"
    out["diff"] = "docs/a.md\n"
    assert pc.main(["e2e", "abc"]) == 0 and capsys.readouterr().out.strip() == "no"
    assert pc.main(["gitleaks"]) == 0
    out["version"] = "8.31.0\n"
    assert pc.main(["gitleaks"]) == 1 and "CI pins gitleaks 8.30.1" in capsys.readouterr().out
    hook = (ROOT / ".githooks/pre-push").read_text()
    assert 'e2e=$(uv run python scripts/push_checks.py e2e "$base")' in hook
    assert '[ "$e2e" = yes ]' in hook


def test_a_venv_symlink_is_ignored_like_the_directory():
    """Retro 1b-v-1: `.venv/` matches only a directory, so a worktree's `.venv` symlink (the way a
    scratch worktree borrows the environment) went in with `git add -A` and read as product code."""
    lines = (ROOT / ".gitignore").read_text().splitlines()
    assert ".venv" in lines and ".venv/" not in lines


def test_every_ci_check_runs_in_the_hook_or_says_why():
    """Retro 5.8c Part 6b (P58-33, third time): gitleaks ran only in CI, so a made-up key in a
    test failed CI after the push. Each CI step runs in the pre-push hook or says why it can't."""
    hook = "\n".join(ln for ln in (ROOT / ".githooks/pre-push").read_text().splitlines()
                     if not ln.lstrip().startswith("#"))   # a comment runs nothing
    assert [t for t in _ci_steps() if ci_step(t) is None] == []
    # and the other way: a CI step deleted leaves its line here, unrun (1b-v-1, round-1 #10)
    assert [k for k in CI_STEPS if k not in _ci_steps()] == []
    assert [v for v in CI_STEPS.values() if not v.startswith("CI only: ") and v not in hook] == []
    assert ci_step("uv run semgrep --config p/python") is None   # a new CI check needs a line
    # exact, never a prefix (PR #40 review): a new step that starts like a known one is new
    assert ci_step("uv run pytest -q -n auto tests/test_new_gate.py") is None
    assert ci_step("uv sync --frozen && uv run new-check") is None
    assert ci_step("uv run pytest -q -n auto -m slow") is None


@pytest.mark.parametrize("paths,want", [
    (["evals/snapshots/golden.json"], True),          # the 6a miss: tiles moved, Playwright skipped
    (["agents/visualization_agent.py"], True),
    (["domain_packs/saas.yaml"], True),
    (["frontend/e2e/logistics_chat.spec.ts"], True),
    (["scripts/ui_check/make_fixture.py"], True),
    (["some_new_package/module.py"], True),           # fail-safe: an unlisted folder runs it
    (["docs/retro-ledger.md", "tests/test_saas.py", "evals/cases/quality/q-49.yaml", "README.md"], False),
    ([], False),
])
def test_a_push_runs_playwright_unless_it_changes_only_docs_tests_or_eval_cases(paths, want):
    assert needs_e2e(paths) is want


def test_the_linux_run_reads_every_test_of_linux_only_behaviour():
    """Retro 6c-fixes-1a (P58-84): Linux-only behaviour was first seen in CI, again (P58-36's
    peak read across exec, P58-59's Arrow exit abort, the RLIMIT tests). The class, not the
    mark: P58-36's tests carry no skipif, they measure a child with PEAK_MB."""
    from scripts.push_checks import linux_tests
    assert linux_tests() == ["tests/test_big_uploads.py", "tests/test_connectors_sources.py",
                             "tests/test_mutation_script.py",   # 1b-v-m m2: the mutant memory bound
                             "tests/test_parser_bounds.py", "tests/test_read_child.py",
                             "tests/test_read_minors.py",   # 1b-3d-2: the OOM-score probe on /proc
                             "tests/test_share_links.py"]


@pytest.mark.parametrize("paths,want", [
    (["connectors/csv_connector.py"], True),       # P58-59 and the reader's limits
    (["memory/session_data.py"], True),            # the parquet read on the caller's thread
    (["tests/test_share_links.py"], True),         # P58-36's test
    (["tests/conftest.py"], True),                 # PEAK_MB lives there
    (["uv.lock"], True),                           # an Arrow bump
    (["scripts/linux_tests.sh"], True),            # the runner itself (review)
    (["agents/insight_agent.py", "docs/x.md", "tests/test_saas.py", "frontend/a.ts"], False),
    ([], False),
])
def test_a_push_runs_the_linux_tests_when_it_touches_what_they_read(paths, want):
    from scripts.push_checks import needs_linux
    assert needs_linux(paths, ["tests/test_share_links.py"]) is want


def test_a_red_eval_names_each_failing_case_and_the_command_that_shows_it(tmp_path):
    (tmp_path / "quality-1.json").write_text(json.dumps({"runs": {
        "q-49-saas": [{"passed": False}], "q-01-ok": [{"passed": True}]}}))
    assert failed(tmp_path) == [
        f"  q-49-saas: uv run python -m evals.report {tmp_path / 'quality-1.json'} q-49-saas"]


@pytest.mark.parametrize("answer,code,force,stops,warns", [
    ("yes", 0, "0", False, False),
    ("yes", 1, "0", True, False),       # a red Linux test stops the push
    ("yes", 137, "0", True, False),     # killed for memory is red too
    ("yes", 90, "0", False, True),      # no colima at 8 GiB: said last, CI is the first Linux run
    ("yes", 90, "1", True, False),      # PREPUSH_LINUX=1 makes it a stop
    ("yes", 3, "0", True, False),       # pytest's INTERNALERROR is red, never "didn't run" (review)
    ("no", 1, "0", False, False),       # not asked: never run
    ("no", 0, "1", False, False),       # PREPUSH_LINUX=1 runs it anyway
    ("maybe", 0, "0", True, False),     # any other answer stops (the e2e rule)
])
def test_the_hooks_linux_block_runs_stops_or_warns(tmp_path, answer, code, force, stops, warns):
    """Retro 6c-fixes-1a (P58-84): the real block of the hook, `uv` and the script stubbed."""
    hook = (ROOT / ".githooks/pre-push").read_text()
    start = hook.index("linux=$(uv run python scripts/push_checks.py linux")
    block = hook[start:hook.index("\nfi\n", hook.index("lcode=0", start)) + 4]
    (tmp_path / "scripts").mkdir()
    stub = tmp_path / "scripts" / "linux_tests.sh"
    stub.write_text(f"#!/bin/sh\necho RAN\nexit {code}\n")
    stub.chmod(0o755)
    script = (f"set -euo pipefail\nbase=x\nPREPUSH_LINUX={force}\nuv() {{ echo {answer}; }}\n"
              f"{block}\necho \"DONE warn=$linux_warn\"\n")
    got = subprocess.run(["bash", "-c", script], cwd=tmp_path, capture_output=True, text=True)
    assert (got.returncode != 0) is stops, got.stdout + got.stderr
    assert ("didn't run" in got.stdout) is warns
    assert ("RAN" in got.stdout) is (answer == "yes" or force == "1")


def test_the_hook_calls_both_decisions():
    hook = (ROOT / ".githooks" / "pre-push").read_text()
    assert "scripts/push_checks.py e2e" in hook and "scripts/push_checks.py failed" in hook


def test_the_linux_tests_collect_where_git_is_missing():
    """The guards' push: the Linux image has no git and gets copies, never a checkout, and
    test_mutation_script.py ran git at import (since 2026-11-23, unseen: no push touched what the
    Linux run reads). Each Linux-only test file collects with git off the PATH."""
    import os
    import sys
    from scripts.push_checks import linux_tests
    env = {**os.environ, "PATH": str(Path(sys.executable).parent), "ENCRYPTION_KEY": "x"}
    got = subprocess.run([sys.executable, "-m", "pytest", "--co", "-q", "-p", "no:cacheprovider",
                          *linux_tests()], cwd=ROOT, env=env, capture_output=True, text=True)
    assert got.returncode == 0, got.stdout[-600:]


# scripts/linux_tests.sh runs on the Mac, against colima, with its bsdtar (`--no-mac-metadata`):
# where tar is GNU (CI's runner) it can't run, and a test expecting it to fail would pass for that
# reason (CI, PR #61's first run). The hook runs these on the Mac.
_BSDTAR = "bsdtar" in subprocess.run(["tar", "--version"], capture_output=True, text=True).stdout
needs_bsdtar = pytest.mark.skipif(not _BSDTAR, reason="linux_tests.sh runs on the Mac's bsdtar")


@needs_bsdtar
def test_the_linux_image_gets_a_checkout_with_cis_history_never_bare_copies(tmp_path):
    """Retro 1b-3b-2-3b (P58-81, 4th): the image got the repo's files with no `.git`, so a test that
    reads git (a plant's `git worktree add`) failed only there, green in CI's full-history checkout.
    The script, docker and colima stubbed: what it sends, unpacked as the container does, is a
    checkout of HEAD with every ref CI fetches (origin/main among them)."""
    import os
    import tarfile
    if subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"], capture_output=True).returncode:
        pytest.skip("not a git checkout")
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    sent = tmp_path / "sent.tar"
    argv = tmp_path / "argv"
    (bin_ / "docker").write_text(f'#!/bin/sh\n[ "$1" = run ] && {{ printf "%s\\n" "$@" > "{argv}"; '
                                 f'cat > "{sent}"; }}\nexit 0\n')
    (bin_ / "colima").write_text('#!/bin/sh\necho \'{"status": "Running", "memory": 8589934592}\'\n')
    for f in bin_.iterdir():
        f.chmod(0o755)
    got = subprocess.run(["bash", "scripts/linux_tests.sh", "tests/test_push_checks.py"], cwd=ROOT,
                         env={**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}"},
                         capture_output=True, text=True)
    assert got.returncode == 0, got.stdout + got.stderr
    # the container unpacks, makes the checkout, and only then runs pytest, each on the last's
    # success (review, pr-test-analyzer 9: a checkout dropped or `;` for `&&` ran pytest on copies)
    assert re.search(r"tar -xi -C /src && sh /src/scripts/linux_checkout\.sh /src &&\s+"
                     r"/venv/bin/python -m pytest", argv.read_text()), argv.read_text()
    src = tmp_path / "src"
    with tarfile.open(sent, ignore_zeros=True) as tar:   # the container's `tar -xi`
        tar.extractall(src, filter="tar")
    (src / "README.md").write_text("an edit the branch hasn't committed\n")
    done = subprocess.run(["sh", str(src / "scripts" / "linux_checkout.sh"), str(src)],
                          capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr

    def git(repo, *args):
        return subprocess.run(["git", "-C", str(repo), *args], capture_output=True,
                              text=True).stdout.rstrip("\n")   # status's first column is a space
    assert git(src, "rev-parse", "HEAD") == git(ROOT, "rev-parse", "HEAD")
    # origin/main as the host last fetched it from GitHub, as CI's checkout has it, never the
    # host's local main (review: a stale main gave another base); CI's own checkout has no local main
    assert git(src, "rev-parse", "origin/main") == git(ROOT, "rev-parse", "origin/main")
    # nothing local beyond what CI fetches: no branches, stash or notes (security review, low 1)
    assert git(src, "for-each-ref", "refs/heads", "refs/stash", "refs/notes") == ""
    # the copied files are the working tree: an uncommitted change reads as one (pr-test-analyzer 6)
    assert " M README.md" in git(src, "status", "--porcelain").splitlines()
    assert git(src, "ls-files", "--error-unmatch", "scripts/mutation.py") == "scripts/mutation.py"


@needs_bsdtar
def test_a_file_the_image_never_gets_fails_the_linux_run(tmp_path):
    """Review (code-review 3, silent-failure hunt): the files' archive is the first of two, and its
    failure was lost to the group's last status: a partial tree could run green."""
    import os
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "docker").write_text('#!/bin/sh\n[ "$1" = run ] && cat > /dev/null\nexit 0\n')
    (bin_ / "colima").write_text('#!/bin/sh\necho \'{"status": "Running", "memory": 8589934592}\'\n')
    tar = subprocess.run(["which", "tar"], capture_output=True, text=True).stdout.strip()
    # the files' archive (it reads its list from stdin) fails; the bundle's still succeeds
    (bin_ / "tar").write_text(f'#!/bin/sh\ncase "$*" in *"-T -"*) cat > /dev/null; exit 1;; esac\n'
                              f'exec {tar} "$@"\n')
    for f in bin_.iterdir():
        f.chmod(0o755)
    got = subprocess.run(["bash", "scripts/linux_tests.sh", "tests/test_push_checks.py"], cwd=ROOT,
                         env={**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}"},
                         capture_output=True, text=True)
    assert got.returncode != 0, got.stdout + got.stderr


HANDOFF = ("## Parts\n- [x] **1a** done\n- [ ] **2** later\n  - [ ] **1b-x** (~4 h): the work\n"
           "  - [ ] **1b-y: the words after the id** (~2 h)\n  - [ ] **1b-z later** words\n")
P = "docs/handoff/phase5_8c.md"


@pytest.mark.parametrize("branch,entry", [
    ("5.8c-1b-x", "1b-x"),       # its own entry, still unticked
    ("5.8c-1b-y", "1b-y"),       # the entry's id, then words in its bold (review)
    ("5.8c-1b-z", "1b-z"),       # the id, a space, words
    ("5.8c-1b-x-retro", None),   # a retro has no entry of its own
    ("5.8c-1b-2", None),         # ends like the entry "2" but is another id: whole ids only
    ("5.8c-1b", None),           # a prefix of the entry's id is another id
    ("5.8d-1b-x", None),         # another phase's branch: its own handoff only (pr-test-analyzer 4)
    ("main", None), ("HEAD", None), ("", None),   # main, a detached checkout, a push in CI
])
def test_a_branch_ticks_its_own_handoff_entry_before_it_merges(branch, entry):
    """Retro 1b-3b-2-3b: the Part merged with its handoff entry unticked, and a branch holding only
    the tick can't pass (every merged branch needs its Part): the tick rides on the Part's branch."""
    from scripts.push_checks import unticked
    want = [f"handoff not ticked: {branch} is {P}'s **{entry}**: tick it in this branch"] if entry else []
    assert unticked(branch, {P: HANDOFF}) == want
    assert unticked(branch, {P: HANDOFF.replace("[ ] **", "[x] **")}) == []


@pytest.mark.parametrize("ci", [True, False])
def test_the_tick_stops_ci_and_the_hook_only_warns(tmp_path, monkeypatch, capsys, ci):
    """The wiring, through `push_checks.py evidence`: CI (the merge gate, GITHUB_HEAD_REF set) stops
    an unticked Part; the hook, on any push of unfinished work, says it and lets it through (code
    review 1: a block there pushes a false tick or --no-verify). The hook reads its own branch."""
    import scripts.evidence
    import scripts.push_checks as pc
    (tmp_path / "phase5_8c.md").write_text(HANDOFF)
    monkeypatch.setattr(pc, "HANDOFF_DIR", tmp_path)
    monkeypatch.setattr(scripts.evidence, "check", lambda *a: [])
    if ci:
        monkeypatch.setenv("GITHUB_HEAD_REF", "5.8c-1b-x")
    else:
        monkeypatch.delenv("GITHUB_HEAD_REF", raising=False)
        real = subprocess.run
        monkeypatch.setattr(pc.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(
            cmd, 0, "5.8c-1b-x\n", "") if cmd[:3] == ["git", "rev-parse", "--abbrev-ref"] else real(cmd, **kw))
    assert pc.main(["evidence", "HEAD"]) == (1 if ci else 0)
    out = capsys.readouterr().out
    assert "phase5_8c.md's **1b-x**: tick it in this branch" in out
    assert ("warning: handoff not ticked" in out) is not ci   # the hook's line is a warning


def test_a_hung_test_fails_instead_of_hanging_the_run(pytestconfig):
    """Retro 1b-3b-1 (P58-107): a planted bug left a request waiting on a semaphore for ever and the
    plant run hung for 10 min. Every test has a bound (mutation.py's PYTEST_TIMEOUT overrides it)."""
    assert pytestconfig.getini("timeout") == "900"


# The longest nightly shard, in minutes (the nightly fix's dispatch run, backend (0),
# docs/proof/nightly/nightly.txt): with the cap it must fit the backend job's limit
NIGHTLY_SHARD_MIN = 103


def test_a_property_tests_bound_scales_with_its_own_examples_capped(monkeypatch):
    """Nightly fix (P58-107, 2nd): the 900 s bound was 3× the slowest call at the `ci` profile's 25
    examples; the nightly's `deep` draws 500, and 19 property tests timed out. A Hypothesis test's
    bound scales with the examples it draws itself, capped so a hang still fails with its stack
    inside the backend job's limit. A bound given by hand (`--timeout`, PYTEST_TIMEOUT) wins."""
    from types import SimpleNamespace

    from hypothesis import given, settings, strategies as st

    from tests.conftest import PROPERTY_CAP_S, _bound_property_tests, _property_bound
    assert _property_bound(900, 25, 25, 3600) is None
    assert _property_bound(900, 3, 25, 3600) is None
    assert _property_bound(900, 50, 25, 3600) == 1800
    assert _property_bound(900, 100, 25, 3600) == 3600

    @settings(max_examples=500)
    @given(st.integers())
    def deep(x):
        pass

    @settings(max_examples=3)
    @given(st.integers())
    def few(x):
        pass

    def plain():
        pass

    class Item:
        def __init__(self, f):
            self.function, self.marks = f, []

        def add_marker(self, m):
            self.marks.append(m)

    def run(timeout_flag=None):
        items = [Item(deep), Item(few), Item(plain)]
        _bound_property_tests(SimpleNamespace(getvalue=lambda k: timeout_flag, getini=lambda k: "900",
                                              pluginmanager=SimpleNamespace(hasplugin=lambda n: True)),
                              items)
        return [[m.args for m in i.marks] for i in items]

    monkeypatch.delenv("PYTEST_TIMEOUT", raising=False)
    assert run() == [[(PROPERTY_CAP_S,)], [], []]
    assert run(timeout_flag=0.0) == [[], [], []]   # `--timeout=0` while debugging
    monkeypatch.setenv("PYTEST_TIMEOUT", "40")     # mutation.py's bound
    assert run() == [[], [], []]
    # the job's limit: a nightly's fits its longest shard and one hung property test; a PR's
    # shard (13–30 min) gets an hour, so a hung PR run holds no runner 4 h (security review)
    limit = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]["backend"]["timeout-minutes"]
    nightly_min, pr_min = map(int, re.fullmatch(r"\$\{\{ \(github\.event_name == 'schedule' \|\| "
                                                r"inputs\.nightly\) && (\d+) \|\| (\d+) \}\}", limit).groups())
    assert PROPERTY_CAP_S / 60 + NIGHTLY_SHARD_MIN < nightly_min, \
        "a hung property test must fail with its stack before GitHub kills the job"
    assert pr_min == 60


def test_the_nightlys_own_path_bare_given_under_deep_is_bounded(monkeypatch):
    """Review (pr-test-analyzer 8): the 19 timeouts were bare `@given` tests taking `deep`'s 500
    from the loaded profile, not an explicit `@settings`. Loaded here and restored.
    1b-3c retro: PYTEST_TIMEOUT unset, as the bound reads it (mutation.py's runs set it: red)."""
    monkeypatch.delenv("PYTEST_TIMEOUT", raising=False)
    from types import SimpleNamespace

    from hypothesis import given, settings, strategies as st

    from tests.conftest import PROPERTY_CAP_S, _bound_property_tests
    was = settings._current_profile
    try:
        settings.load_profile("deep")

        @given(st.integers())
        def bare(x):
            pass
    finally:
        settings.load_profile(was)

    class Item:
        function, marks = bare, []

        def add_marker(self, m):
            self.marks.append(m)

    item = Item()
    _bound_property_tests(SimpleNamespace(getvalue=lambda k: None, getini=lambda k: "900",
                                          pluginmanager=SimpleNamespace(hasplugin=lambda n: True)), [item])
    assert [m.args for m in item.marks] == [(PROPERTY_CAP_S,)]


def test_the_bound_says_when_it_cant_read_a_tests_examples_and_skips_without_the_plugin(monkeypatch):
    """Review (silent-failure, code review): Hypothesis' settings attribute is private; renamed, every
    property test would fall back to 900 s silently. And `-p no:timeout` has no `timeout` value."""
    monkeypatch.delenv("PYTEST_TIMEOUT", raising=False)   # 1b-3c retro: as above
    from types import SimpleNamespace

    from tests.conftest import _bound_property_tests

    def renamed():
        pass
    renamed.is_hypothesis_test = True

    class Item:
        function, marks = renamed, []

        def add_marker(self, m):
            self.marks.append(m)

    def config(plugin):
        def nope(k):
            raise ValueError(f"no option named {k!r}")
        return SimpleNamespace(getvalue=nope, getini=nope,
                               pluginmanager=SimpleNamespace(hasplugin=lambda n: plugin))
    _bound_property_tests(config(False), [Item()])   # without pytest-timeout: nothing, no error
    # a nested pytest loading this conftest outside the repo (mutation's mutant runs): no ini
    # timeout, nothing to scale from (the hook's Linux run, INTERNALERROR: float(''))
    item = Item()
    _bound_property_tests(SimpleNamespace(getvalue=lambda k: None, getini=lambda k: "",
                                          pluginmanager=SimpleNamespace(hasplugin=lambda n: True)), [item])
    assert item.marks == []
    with pytest.raises(pytest.UsageError, match="_hypothesis_internal_use_settings"):
        _bound_property_tests(SimpleNamespace(getvalue=lambda k: None, getini=lambda k: "900",
                                              pluginmanager=SimpleNamespace(hasplugin=lambda n: True)),
                              [Item()])


def test_the_nightly_runs_on_a_branch_and_a_merge_cant_cancel_it():
    """Nightly fix: a merge's push run cancelled the running nightly (12-12, 12-13: one
    concurrency group per ref), and a break only the deep nightly sees merged unseen (P58-21): a
    dispatch runs the nightly on any branch, in its own group, never cancelled by another."""
    ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    assert ci[True]["workflow_dispatch"]["inputs"]["nightly"]["type"] == "boolean"
    nightly = "github.event_name == 'schedule' || inputs.nightly"
    env = ci["jobs"]["backend"]["env"]
    assert nightly in env["TEST_ORDER_SEED"] and nightly in env["HYPOTHESIS_PROFILE"]
    group, cancel = ci["concurrency"]["group"], str(ci["concurrency"]["cancel-in-progress"])
    assert f"({nightly}) && 'nightly' || 'change'" in group
    assert cancel.replace(" ", "") == "${{!(" + nightly.replace(" ", "") + ")}}"
    assert "timeout-minutes" in ci["jobs"]["backend"]


def test_no_ci_step_or_host_script_makes_a_local_main():
    """Retro 1b-3d-2-mutants (D1-59, the 14th): CI's "a local main" step and the AWS host's
    sync.sh made one, so a script reading the bare ref passed there and measured the Mac's stale
    copy here. Readers take origin/main (`push_checks.base_ref`); with no producer, a new reader
    of local main fails in CI's branch checkout. fetch-depth 0 is what gives CI its origin/main."""
    ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    runs = [(job, s["run"]) for job, j in ci["jobs"].items() for s in j.get("steps", []) if "run" in s]
    makes = re.compile(r"refs/heads/main|git branch[^\n]*\bmain\b")
    assert not [(job, r) for job, r in runs if makes.search(r)]
    assert not makes.search((ROOT / "scripts/aws_host.sh").read_text())
    checkout = next(s for s in ci["jobs"]["backend"]["steps"] if s.get("uses", "").startswith("actions/checkout"))
    assert checkout["with"]["fetch-depth"] == 0


# Retro 1b-3b-1 (PR2-04 recurrence): `_start` gained a parameter; tests/test_read_gate.py calls it,
# but the branch never touched that file, so the hook skipped it and CI went red first.
_TESTS = {
    "tests/test_a.py": "from api.routes import imports as route\n",
    "tests/test_b.py": "import api.routes.imports\n",
    "tests/test_c.py": "from api.routes.imports import _start\n",
    "tests/test_d.py": "from api.routes import (\n    datasets,\n    imports,\n)\n",
    "tests/test_e.py": "from api.routes import datasets\nimport api.routes.importsx\n",
    "tests/test_f.py": "def f():\n    from api.routes import imports\n",
}


def test_the_audits_ignores_live_once_with_a_review_date_that_stops_it_when_passed():
    """Retro 1b-3d-2 (P58-124, P58-33 recurrences): the ignore list was three copies (ci.yml, the
    hook, CI_STEPS) and prose, so a new advisory took three edits and a failed push; its review
    dates were prose nothing read. One table builds the command; a date passed stops the audit
    the way a new advisory does, in CI and in the hook, never in pytest (old commits bisect)."""
    from datetime import date

    from scripts.push_checks import AUDIT_IGNORES, audit_command, audit_expired
    cmd = audit_command("req.txt")
    # every word before the ignores (post-green audit: `--no-deps` could go unseen)
    assert cmd[:6] == ["uvx", "pip-audit==2.10.1", "-r", "req.txt", "--disable-pip", "--no-deps"]
    assert [cmd[i + 1] for i, a in enumerate(cmd) if a == "--ignore-vuln"] == list(AUDIT_IGNORES)
    first = min(review for _, _, review in AUDIT_IGNORES.values())
    assert audit_expired(date.fromisoformat(first)) == []   # due on the day, not before
    late = audit_expired(date.fromisoformat(first).replace(year=date.fromisoformat(first).year + 1))
    assert len(late) == len(AUDIT_IGNORES) and all("review" in m and "drop the ignore" in m
                                                   for m in late), late
    # no copy left: the workflow and the hook call the one command
    for f in (".github/workflows/ci.yml", ".githooks/pre-push"):
        text = (ROOT / f).read_text()
        assert "--ignore-vuln" not in text and "push_checks.py pip-audit" in text, f


def test_a_passed_review_day_stops_the_audit_before_it_runs(monkeypatch, capsys):
    import scripts.push_checks as pc
    monkeypatch.setattr(pc, "AUDIT_IGNORES", {"CVE-1": ("pkg 1.0", "why", "2000-01-01")})
    ran = []
    monkeypatch.setattr(pc.subprocess, "run", lambda *a, **k: ran.append(a))
    assert pc.main(["pip-audit", "req.txt"]) == 1 and ran == []
    assert "CVE-1 (pkg 1.0) passed its review 2000-01-01" in capsys.readouterr().out


def test_the_audit_passes_its_own_exit_and_every_review_day_is_a_date(monkeypatch):
    """Review (1b-3d-2 env): the CLI's exit was never pinned (a `return 0` would pass a real
    advisory), and a day typed "2027-1-6" compared as a string stretched its expiry a year."""
    from datetime import date

    import scripts.push_checks as pc
    for _, _, review in pc.AUDIT_IGNORES.values():
        assert date.fromisoformat(review).isoformat() == review, review
    monkeypatch.setattr(pc, "AUDIT_IGNORES", {"CVE-1": ("pkg 1.0", "why", "9999-01-01")})
    seen = []
    monkeypatch.setattr(pc.subprocess, "run", lambda cmd, **k: (
        seen.append(cmd), subprocess.CompletedProcess(cmd, 3))[1])
    assert pc.main(["pip-audit", "r.txt"]) == 3 and seen == [pc.audit_command("r.txt")]
    monkeypatch.setattr(pc, "AUDIT_IGNORES", {"CVE-1": ("pkg 1.0", "why", "2027-1-6")})
    with pytest.raises(ValueError, match="Invalid isoformat string: '2027-1-6'"):
        pc.audit_expired(date(2027, 2, 1))   # a malformed day is refused, never read as a string


def test_the_readers_command_reads_gits_paths_and_prints_test_files(monkeypatch, capsys):
    """Review (1b-3d-2 env, the class P58-33): only `doc_readers` was tested; a broken `-z` split
    or a mis-keyed test path printed nothing, exit 0, and the hook dropped the doc pick unseen."""
    import scripts.push_checks as pc
    seen = []
    monkeypatch.setattr(pc.subprocess, "run", lambda *a, **k: seen.append(a[0]) or
                        subprocess.CompletedProcess(
        a[0], 0, stdout="CLAUDE.md\0docs/a b.md\0docs/proof/nightly/nightly.txt\0"))
    assert pc.main(["readers", "origin/main"]) == 0
    assert seen == [["git", "diff", "--name-only", "-z", "origin/main", "HEAD"]]   # diff_mutants
    words = capsys.readouterr().out.split()
    assert "tests/test_steering_size.py" in words, words
    assert all(pc.TEST_FILE.fullmatch(w) for w in words), words
    # exactly the docs' readers: -z's trailing empty field names every test (post-green audit),
    # and a helper under tests/ that isn't a test file is never one (conftest names nightly.txt)
    tests = {str(p.relative_to(ROOT)): p.read_text() for p in sorted(ROOT.glob("tests/**/*.py"))}
    assert "docs/proof/nightly/nightly.txt" in tests["tests/conftest.py"]
    assert words == pc.doc_readers(["CLAUDE.md", "docs/a b.md", "docs/proof/nightly/nightly.txt"], {
        k: v for k, v in tests.items() if pc.TEST_FILE.fullmatch(k)}), words
    assert len(words) < len(tests) // 2, len(words)
    for opt in ("--output=x", "-p"):   # a base that is an option, refused (by base_ref)
        with pytest.raises(SystemExit) as e:
            pc.main(["readers", opt])
        assert e.value.code == 2 and f"{opt!r} is one of git's options" in capsys.readouterr().err
    monkeypatch.setattr(pc, "linux_tests", lambda: ["tests/test_l.py"])
    assert pc.main(["linux-tests"]) == 0   # the command after readers is still its own
    assert capsys.readouterr().out == "tests/test_l.py\n" and len(seen) == 1


def test_push_checks_imports_only_the_standard_library_at_its_top():
    """CI's security job runs it with `uv run --no-project` (no project env): a third-party
    import at its top would break the audit step (review, 1b-3d-2 env)."""
    import ast
    import sys
    tree = ast.parse((ROOT / "scripts/push_checks.py").read_text())
    tops = {(a.name if isinstance(n, ast.Import) else n.module).split(".")[0]
            for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))
            for a in (n.names if isinstance(n, ast.Import) else [n])}
    assert tops - set(sys.stdlib_module_names) == set(), tops


def test_a_changed_doc_runs_the_tests_that_name_it_by_path_name_or_folder():
    """Retro 1b-3d-2 (P58-127, P58-33 recurrences): a doc edit imports nothing, so the importer
    pick never ran its guard, and the guards' hand list missed the next one. A changed file that
    isn't Python picks every test naming its path, its file name, or its folder as a quoted
    path part, the way the note guards spell it (`ROOT / "docs" / "baselines"`)."""
    from scripts.push_checks import doc_readers
    tests = {
        "tests/test_note.py": 'NOTES = ROOT / "docs" / "baselines"\n',
        "tests/test_led.py": 'LEDGER = ROOT / "docs" / "retro-ledger.md"\n',
        "tests/test_hand.py": 'SRC = {"x": ("docs/handoff/phase5_8c.md", "## Standing")}\n',
        "tests/test_cap.py": 'text = (ROOT / "CLAUDE.md").read_text()\n',
        "tests/test_other.py": 'from agents import x\n# baselines in a comment, unquoted\n',
        "tests/test_docs.py": 'D = ROOT / "docs"\n',
    }
    assert doc_readers(["docs/baselines/phase5_8x.md"], tests) == ["tests/test_note.py"]
    # a name two folders share picks both: one test too many, never one too few
    assert doc_readers(["docs/baselines/phase5_8c.md"], tests) == ["tests/test_hand.py",
                                                                  "tests/test_note.py"]
    assert doc_readers(["docs/retro-ledger.md"], tests) == ["tests/test_led.py"]
    assert doc_readers(["docs/handoff/phase5_8c.md"], tests) == ["tests/test_hand.py"]
    assert doc_readers(["CLAUDE.md"], tests) == ["tests/test_cap.py"]
    # code is the importer pick's; a test file is in $touched; "docs" alone names every doc
    assert doc_readers(["agents/x.py", "tests/test_note.py", "docs/new.md"], tests) == []


def test_a_push_runs_every_test_that_imports_a_changed_module():
    from scripts.push_checks import importers
    changed = ["api/routes/imports.py", "docs/x.md", "frontend/a.ts"]
    assert importers(changed, _TESTS) == ["tests/test_a.py", "tests/test_b.py", "tests/test_c.py",
                                          "tests/test_d.py", "tests/test_f.py"]


def test_a_changed_package_init_runs_every_test_under_the_package():
    from scripts.push_checks import importers
    assert importers(["api/routes/__init__.py"], _TESTS) == sorted(_TESTS)


def test_an_importer_runs_only_when_it_names_a_changed_definition():
    """Every importer of a module whose message text changed was 53 of 133 files, 10 min: a test
    runs when it names a top-level definition whose code changed."""
    from scripts.push_checks import importers
    names = {"api/routes/imports.py": {"_start"}}
    tests = {**_TESTS, "tests/test_g.py": "from api.routes import imports\nimports._start(1)\n"}
    assert importers(["api/routes/imports.py"], tests, names) == ["tests/test_c.py", "tests/test_g.py"]


def test_the_changed_definitions_are_read_from_the_code_not_the_lines():
    from scripts.push_checks import changed_defs
    old = "import os\nX = 1\n\ndef f():\n    return 1\n\nclass C:\n    def m(self):\n        pass\n"
    new = "import os\nX = 1\n\n\ndef f():  # moved\n    return 2\n\nclass C:\n    def m(self):\n        return 0\n\ndef g():\n    pass\n"
    assert changed_defs(old, new) == {"f", "C", "g"}
    assert changed_defs(None, new) is None and changed_defs(old, "def (") is None


@pytest.mark.parametrize("old, new", [
    ("try:\n    import a\nexcept ImportError:\n    a = None\n",
     "try:\n    import b\nexcept ImportError:\n    b = None\n"),         # a fallback block
    ("app.add_middleware(A)\n", "app.add_middleware(B)\n"),          # a call at import
    ("a, b = 1, 2\n", "a, b = 1, 3\n"),                              # a tuple target
    ("D = {}\nD['k'] = 1\n", "D = {}\nD['k'] = 2\n"),                # a subscript target
    ("X = 1\n", None),                                               # the module deleted
])
def test_a_change_no_name_covers_runs_every_importer(old, new):
    """The guards' review: these gave an empty set, so no importer ran (PR2-04 again)."""
    from scripts.push_checks import changed_defs
    assert changed_defs(old, new) is None


def test_an_import_a_rebinding_or_an_overload_is_its_names_change():
    from scripts.push_checks import changed_defs
    assert changed_defs("from a import f\n", "from b import f\n") == {"f"}
    assert changed_defs("import a.b as c\n", "import a.d as c\n") == {"c"}
    assert changed_defs("X = [1]\nX += [2]\n", "X = [3]\nX += [2]\n") == {"X"}
    assert changed_defs("@o\ndef f(a): ...\n@o\ndef f(b): ...\n",
                        "@o\ndef f(c): ...\n@o\ndef f(b): ...\n") == {"f"}
    assert changed_defs('"""One."""\nX = 1\n', '"""Two."""\nX = 1\n') == set()   # docstring


def test_the_importers_command_reads_base_and_head_deletions_and_only_test_files(monkeypatch, capsys):
    """PR2-04 replayed through main: `_start` gained a parameter, test_read_gate names it. A
    deleted module runs every importer; a file name that isn't a test file is never passed on."""
    import scripts.push_checks as pc
    calls, head = [], {"api/routes/imports.py": "def _start(a, b):\n    pass\n"}
    diffed = {"out": "api/routes/imports.py\0docs/a.md\0"}

    def run(cmd, **kw):
        calls.append(cmd)
        if cmd[1] == "ls-files":
            return subprocess.CompletedProcess(
                cmd, 0, "tests/test_read_gate.py\0tests/test_retro_ledger.py\0tests/test_x -p evil.py\0", "")
        if cmd[1] == "diff":
            return subprocess.CompletedProcess(cmd, 0, diffed["out"], "")
        ref, path = cmd[2].split(":", 1)
        text = "def _start(a):\n    pass\n" if ref == "base" else head.get(path)
        return subprocess.CompletedProcess(cmd, 0 if text is not None else 128, text or "", "")
    monkeypatch.setattr(pc.subprocess, "run", run)
    assert pc.main(["importers", "base"]) == 0
    assert capsys.readouterr().out.split() == ["tests/test_read_gate.py"]
    diff = next(c for c in calls if c[1] == "diff")
    assert "--no-renames" in diff and not any(c.startswith("--diff-filter") for c in diff)
    head["api/routes/imports.py"] = "def _start(a):\n    pass\n"         # no change: no importer
    assert pc.main(["importers", "base"]) == 0 and capsys.readouterr().out.split() == []
    del head["api/routes/imports.py"]                                   # deleted: every importer
    assert pc.main(["importers", "base"]) == 0
    assert capsys.readouterr().out.split() == ["tests/test_read_gate.py"]
    diffed["out"] = "tests/conftest.py\0"                     # its fixtures reach all, importer or not
    assert pc.main(["importers", "base"]) == 0
    assert capsys.readouterr().out.split() == ["tests/test_read_gate.py", "tests/test_retro_ledger.py"]


def test_a_module_named_in_a_string_is_imported():
    """The guards' review: `monkeypatch.setattr("connectors.imports.X", …)` reaches the module
    with no import statement (tests/test_reader_guards.py)."""
    from scripts.push_checks import importers
    tests = {"tests/test_i.py": 'def t(mp):\n    mp.setattr("connectors.imports.THROTTLE_WAIT_S", 0)\n'}
    assert importers(["connectors/imports.py"], tests,
                     {"connectors/imports.py": {"THROTTLE_WAIT_S"}}) == ["tests/test_i.py"]


def test_an_importer_must_spell_the_name_whole():
    from scripts.push_checks import importers
    tests = {"tests/test_h.py": "from api.routes import imports\nimports._start_x()\n"}
    assert importers(["api/routes/imports.py"], tests, {"api/routes/imports.py": {"_start"}}) == []
    assert importers(["api/routes/imports.py"], tests, {"api/routes/imports.py": None}) == ["tests/test_h.py"]


def test_the_hook_runs_the_changed_modules_importers():
    hook = (ROOT / ".githooks" / "pre-push").read_text()
    assert "scripts/push_checks.py importers" in hook and "$importers" in hook


def _image_key(tmp_path, pyproject: str, lock: str, script: str | None = None) -> str:
    """The key linux_tests.sh tags its image with: its own recipe block and `h=` line, run in a
    directory holding these files (the `h=` line alone sees no recipe)."""
    script = script or (ROOT / "scripts" / "linux_tests.sh").read_text()
    block = script[script.index("dockerfile='"):]
    block = block[:block.index("\n", block.index("\nh=") + 1)]
    (tmp_path / "pyproject.toml").write_text(pyproject)
    (tmp_path / "uv.lock").write_text(lock)
    return subprocess.run(["bash", "-c", block + '\nprintf %s "$h"'], cwd=tmp_path,
                          capture_output=True, text=True, check=True).stdout


def test_the_linux_image_is_keyed_by_the_lock_and_the_recipe_never_a_tool_setting(tmp_path):
    """Retro 2-tools (P58-125 recurred): deleting `[tool.mutmut]`'s also_copy re-keyed the image,
    and its rebuild's sync failed on DNS 5 of 5. The image's `uv sync --frozen` installs only what
    uv.lock lists (requires-python, dependencies, extras, groups), so the key is the lock and the
    recipe: an edit elsewhere in pyproject.toml rebuilds nothing."""
    base = '[project]\nname = "x"\n\n[tool.mutmut]\nalso_copy = ["a"]\n'
    key = _image_key(tmp_path, base, "version = 1\n")
    assert len(key) == 12
    assert _image_key(tmp_path, base.replace('["a"]', '["b"]'), "version = 1\n") == key
    assert _image_key(tmp_path, base, "version = 2\n") != key
    script = (ROOT / "scripts" / "linux_tests.sh").read_text()
    assert _image_key(tmp_path, base, "version = 1\n",
                      script.replace("libodbc2 git", "libodbc2 git curl", 1)) != key


@pytest.mark.parametrize("fails, ok", [(0, True), (2, True), (5, False)])
def test_the_linux_images_dependency_sync_outlasts_a_dns_drop_and_still_fails_for_good(
        tmp_path, fails, ok):
    """1b-3c: colima's resolver dropped lookups mid `uv sync` three times running (a single lookup
    passed): the image never built and the Linux tests never ran. The recipe's sync is retried a
    bounded number of times with fewer downloads at once, and a sync that never works still fails
    the build. Run here: the recipe's own RUN line, a fake uv failing `fails` times."""
    script = (ROOT / "scripts" / "linux_tests.sh").read_text()
    run = next(ln for ln in script.splitlines() if "uv sync" in ln).removeprefix("RUN ").rstrip("'")
    assert "UV_CONCURRENT_DOWNLOADS=4" in script
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    count = tmp_path / "count"
    count.write_text("0")
    (bin_ / "uv").write_text(f'#!/bin/sh\nn=$(($(cat {count}) + 1)); echo $n > {count}\n'
                             f'[ $n -gt {fails} ]\n')
    (bin_ / "sleep").write_text("#!/bin/sh\n")
    for f in bin_.iterdir():
        f.chmod(0o755)
    r = subprocess.run(["/bin/sh", "-c", run], env={"PATH": f"{bin_}:/usr/bin:/bin"},
                       capture_output=True, text=True, timeout=30)
    assert (r.returncode == 0) == ok, r.stdout + r.stderr
    assert int(count.read_text()) == (fails + 1 if ok else 5)   # bounded: 5 tries, never forever


# test_steering_size: retro 2-tools, a CODING_STANDARDS.md edit met its line cap first in CI (no
# test names the file, so the touched-tests pick never ran it)
TREE_GUARDS = ["tests/test_reader_guards.py", "tests/test_prose_audit.py", "tests/test_retro_ledger.py",
               "tests/test_mutation_script.py::test_mutmuts_copy_is_every_tracked_file",
               "tests/test_steering_size.py"]


# the session notes' guards: each reads a doc a session edits, so a note's slip stops the push
# in seconds (retro 1b-3d-2, P58-127 recurrence: an empty Retro failed after a 16-min run)
NOTE_GUARDS = ["tests/test_wall_clock.py", "tests/test_plan_steps.py",
               "tests/test_one_definition.py", "tests/test_untrusted_data.py"]
CONTRACT_GATES = ["tests/test_second_pack.py", "tests/test_replay.py",
                  "tests/test_suite_inputs_unchanged.py"]


def _call(hook: str, start: str) -> str:
    """One pytest command of the hook, its continuation lines included."""
    at = hook.index(start)
    end = at
    while True:
        nl = hook.index("\n", end)
        if not hook[end:nl].rstrip().endswith("\\"):
            return hook[at:nl]
        end = nl + 1


def _fast(hook: str) -> str:
    return _call(hook, "uv run pytest -q -n 8 -rf $guards")


def _always_run(hook: str) -> str:
    """The pytest the hook runs on every push without PREPUSH_FULL (its touched and importers)."""
    return _call(hook, "uv run pytest -q -n 8 -rf $touched")


def test_the_pre_push_checks_its_ports_first_and_always_runs_the_tree_guards():
    """1b-3c pre-merge audit: a live stack left up stopped the push only after its 15-minute run
    (the port check sat beside Playwright, at the end); and the guards that read the whole tree
    ran only when a changed module's importer did, so a docs or harness file met them at review
    or at the AWS record."""
    hook = (ROOT / ".githooks/pre-push").read_text()
    # every port Playwright and the live stack share (second holdout, h5: one dropped went unseen)
    ports = "for port in 3100 8100 54321; do"
    assert hook.index(ports) < hook.index("uv run ruff check .")
    assert hook.index(ports) < hook.index("uv run pytest -q -n 8 -rf $touched")
    guards = hook[hook.index("guards=\""):hook.index("\n", hook.index("guards=\""))]
    assert all(t in guards for t in TREE_GUARDS + NOTE_GUARDS), guards


def test_the_guards_run_first_and_the_long_call_still_names_its_gates():
    """Retro 1b-3d-2 (P58-127 recurrence): the guards ran always but inside the long call, so a
    conftest edit (every test, 16 min) put an empty Retro's failure at its end. They run in
    their own call, with the tests that read a changed doc, before every slow command; the long
    call keeps the contract gates, so it never runs bare (pytest with no file is every test), and
    the tests naming a changed doc (derived; too wide to be fast: 22 files, 285 s measured)."""
    hook = (ROOT / ".githooks/pre-push").read_text()
    fast = _fast(hook)
    assert fast.rstrip().endswith("$guards"), fast   # nothing picked by name in the fast call
    at = hook.index(fast)
    for slow in ("uv run ruff check .", "push_checks.py pip-audit", "gitleaks git", "mutation.py --check",
                 "uv run pytest -q -n 8 -rf $touched", "scripts/linux_tests.sh"):
        assert at < hook.index(slow), slow
    long = _always_run(hook)
    assert all(g in long for g in [*CONTRACT_GATES, "$readers"]), long
    # its cost said before the long call starts, by a test pipefail can't skip (review)
    assert 'grep -qx tests/conftest.py <<< "$changed"' in hook
    assert hook.index("conftest changed") < hook.index("uv run pytest -q -n 8 -rf $touched")


@pytest.mark.parametrize("ref, said", [*((r, "is local main") for r in (
    "main", "heads/main", "refs/heads/main", "main~1", "main^", "Main", "refs/heads/MAIN",
    "main^^", "main~1^2", "main^{commit}", "main@{1}")),   # any suffix (post-green audit)
    ("--output=x", "is one of git's options")])
def test_local_main_is_refused_as_a_base_by_every_script_that_takes_one(ref, said, monkeypatch, capsys):
    """Retro 1b-3d-2-mutants (D1-59, the 14th): local main is never updated here, and each base
    read from it measured an old main. One rule refuses it before any work, in every CLI, exit 2
    (a usage error: 1 is "differs" or "the gate failed" there); any case (the Mac's refs are
    case-blind); a ref starting with `-` too (git would read it as an option: review)."""
    import sys

    from evals import snapshot
    from scripts import diff_mutants, mutation, push_checks
    from scripts.push_checks import base_ref
    for ok in ("origin/main", "HEAD", "41c85b2d", "mainline", "whole:scripts/a.py"):
        assert base_ref(ok) == ok
    calls = [*(lambda c=c: push_checks.main([c, ref]) for c in ("e2e", "linux", "importers", "readers"))]
    if not ref.startswith("-"):   # argparse and diff_mutants' usage refuse an option-like word first
        calls += [lambda: diff_mutants.main([ref, "--check"]), lambda: snapshot.main(["text", ref])]
        for argv in (["--check", ref], ["f", "--lines", ref], ["--changed-since", ref]):
            calls.append(lambda argv=argv: (monkeypatch.setattr(sys, "argv", ["mutation.py", *argv]),
                                            mutation.main()))
    for call in calls:
        with pytest.raises(SystemExit) as e:
            call()
        assert e.value.code == 2 and said in capsys.readouterr().err
    # this interpreter: a plant's worktree has no .venv (plant r5 missed); exit 2 in each, one rule
    # (ledger kept its own `-` copy, exit 1: post-green audit); argparse refuses `-…` first, also 2
    for script in (["scripts/ledger.py", "--wall-clock", ref],
                   *([] if ref.startswith("-") else [["scripts/domain_diff.py", ref]])):
        run = subprocess.run([sys.executable, *script], cwd=ROOT,
                             capture_output=True, text=True, timeout=60)
        assert run.returncode == 2 and said in run.stderr and "worktree" not in run.stderr \
            and "Traceback" not in run.stderr, (script, run.returncode, run.stderr)
