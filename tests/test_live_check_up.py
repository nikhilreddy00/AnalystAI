"""scripts/live_check/up.sh refuses a linked worktree (retro 1b-3d-2, PR26-02 recurrence:
suite.py got the check, up.sh never did; from a worktree its `pg_isready` on :54329 found main's
Postgres, beside a worktree with no .pgdata, so env.sh would make a new key against main's data:
6b L1's bug)."""
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _run(cwd: Path, stubs: Path) -> subprocess.CompletedProcess:
    env = {"PATH": f"{stubs}:/usr/bin:/bin", "HOME": str(cwd)}
    return subprocess.run(["bash", "scripts/live_check/up.sh"], cwd=cwd, env=env,
                          capture_output=True, text=True, timeout=30)


def test_up_refuses_a_linked_worktree_before_it_touches_a_port(tmp_path):
    main = tmp_path / "main"
    (main / "scripts/live_check").mkdir(parents=True)
    shutil.copy(ROOT / "scripts/live_check/up.sh", main / "scripts/live_check/up.sh")
    git = ["git", "-c", "user.email=t@t", "-c", "user.name=t"]
    subprocess.run([*git, "init", "-q", str(main)], check=True)
    subprocess.run([*git, "-C", str(main), "add", "."], check=True)
    subprocess.run([*git, "-C", str(main), "commit", "-qm", "x"], check=True)
    subprocess.run([*git, "-C", str(main), "worktree", "add", "-q", "--detach",
                    str(tmp_path / "wt")], check=True)
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    log = tmp_path / "reached"
    # the first thing past the check asks the port; then initdb stops the run, so nothing starts
    (stubs / "pg_isready").write_text(f"#!/bin/sh\necho port >> {log}\nexit 1\n")
    (stubs / "initdb").write_text("#!/bin/sh\nexit 7\n")
    for s in stubs.iterdir():
        s.chmod(0o755)

    wt = _run(tmp_path / "wt", stubs)
    assert wt.returncode == 1 and not log.exists(), (wt.returncode, wt.stderr)
    assert not (tmp_path / "wt/.live").exists()   # refused before it makes anything
    # where to run it instead: the checkout itself, not its .git (post-green audit)
    assert wt.stderr.endswith(f"main checkout, {main.resolve()}\n"), wt.stderr

    ok = _run(main, stubs)
    assert ok.returncode == 7 and log.read_text() == "port\n", (ok.returncode, ok.stderr)

    # a main checkout whose .git is a symlink: --git-dir and --git-common-dir both say ".git",
    # one side's path read without -P is the link, the other's its target (diff_mutants)
    log.unlink()
    (main / ".git").rename(tmp_path / "store.git")
    (main / ".git").symlink_to(tmp_path / "store.git")
    linked = _run(main, stubs)
    assert linked.returncode == 7 and log.read_text() == "port\n", (linked.returncode, linked.stderr)

    # outside any repository `cd ""` succeeds, and both sides were the same folder: it passed
    # (review: the check's inputs fail closed)
    log.unlink()
    bare = tmp_path / "bare"
    (bare / "scripts/live_check").mkdir(parents=True)
    shutil.copy(ROOT / "scripts/live_check/up.sh", bare / "scripts/live_check/up.sh")
    out = subprocess.run(["bash", "scripts/live_check/up.sh"], cwd=bare,
                         env={"PATH": f"{stubs}:/usr/bin:/bin", "HOME": str(bare),
                              "GIT_CEILING_DIRECTORIES": str(tmp_path)},
                         capture_output=True, text=True, timeout=30)
    assert out.returncode != 0 and not log.exists(), (out.returncode, out.stderr)
