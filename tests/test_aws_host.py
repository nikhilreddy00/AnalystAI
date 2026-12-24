"""scripts/aws_host.sh is CI's backend host (1b-v-2; P58-101's class): the AWS host's databases,
their URLs and the install step are read from ci.yml, so a CI change the host lacks fails here,
not three hours into a run (m2: the MySQL collation; 1b-v-2: `uv sync` without `--extra dev`)."""
import re
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
HOST = (ROOT / "scripts" / "aws_host.sh").read_text()
CI = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())


def _backend() -> dict:
    jobs = [j for j in CI["jobs"].values() if "mssql" in j.get("services", {})]
    assert len(jobs) == 1, "one CI job runs the four databases"
    return jobs[0]


def test_the_host_runs_cis_databases_on_cis_images_and_ports():
    services = _backend()["services"]
    assert len(services) == 4
    for name, svc in services.items():
        ports = svc["ports"][0]
        assert re.search(rf"-p {re.escape(ports)} {re.escape(svc['image'])}\s*$", HOST, re.M), \
            f"{name}: no `docker run ... -p {ports} {svc['image']}` in scripts/aws_host.sh"
        for key, value in svc.get("env", {}).items():
            if "${{" not in str(value):   # CI's per-run password: the host makes its own
                assert f"-e {key}={value} " in HOST, f"{name}: {key}={value}"


def test_the_host_exports_each_url_ci_sets_and_installs_as_ci_does():
    env = _backend()["env"]
    urls = {k for k in env if k.startswith("TEST_") and k.endswith("_URL")}
    assert len(urls) == 6
    for key in urls:
        assert re.search(rf"^export {key}=", HOST, re.M), key
        if "${{" not in env[key]:
            assert f"export {key}={env[key]}" in HOST, key
    installs = {s["run"] for s in _backend()["steps"] if s.get("run", "").startswith("uv sync")}
    assert installs == {"uv sync --frozen --extra dev"}
    assert all(f"\n{i}\n" in HOST for i in installs)


def _written(name: str) -> str:
    """The text aws_host.sh writes to ~/<name> (its heredoc)."""
    m = re.search(rf"cat > /home/ubuntu/{name} <<'EOF'\n(.*?)\nEOF\n", HOST, re.S)
    assert m, f"aws_host.sh writes no ~/{name}"
    return m.group(1) + "\n"


def _stubs(tmp_path, **scripts: str) -> dict:
    import os
    bin_ = tmp_path / "bin"
    bin_.mkdir(parents=True)
    for name, body in {"sudo": '"$@"', **scripts}.items():
        (bin_ / name).write_text(f"#!/bin/bash\n{body}\n")
        (bin_ / name).chmod(0o755)
    return {**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}"}


def test_sync_gives_a_branch_clone_githubs_main_never_the_macs(tmp_path):
    """Retro 1b-3d-1: a clone of the branch from the bundle had no `main` (one AWS cycle lost).
    Retro 1b-3d-2-mutants (D1-59): the bundle then carried the Mac's local main, stale since
    days, as the host's origin/main. It carries the Mac's fetched origin/main, which sync.sh
    puts at the clone's origin/main; the host has no local main."""
    import subprocess

    def git(*a, cwd=tmp_path):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=cwd,
                              check=True, capture_output=True, text=True).stdout.strip()
    git("init", "-q", "--bare", "-b", "main", "gh")
    git("init", "-q", "-b", "main", "src")   # init + remote, never a clone: the source-guard test
    src = tmp_path / "src"                     # reads a clone as one of the repo
    git("remote", "add", "origin", str(tmp_path / "gh"), cwd=src)
    git("commit", "-q", "--allow-empty", "-m", "a", cwd=src)
    git("push", "-q", "origin", "main", cwd=src)
    git("checkout", "-q", "-b", "part", cwd=src)
    git("commit", "-q", "--allow-empty", "-m", "b", cwd=src)
    git("checkout", "-q", "main", cwd=src)   # GitHub's main moves on; the Mac's local main stays
    git("commit", "-q", "--allow-empty", "-m", "c", cwd=src)
    git("push", "-q", "origin", "main", cwd=src)
    git("reset", "-q", "--hard", "HEAD~1", cwd=src)
    git("checkout", "-q", "part", cwd=src)
    gh_main = git("rev-parse", "origin/main", cwd=src)
    assert gh_main != git("rev-parse", "main", cwd=src)
    git("bundle", "create", "-q", str(tmp_path / "repo.bundle"), "part", "refs/remotes/origin/main",
        cwd=src)   # aws_record.sh's bundle (its refs: tests below)
    (tmp_path / "repo").mkdir()   # the host's `git clone -b part repo.bundle repo`, by its steps
    for step in (("init", "-q"), ("remote", "add", "origin", str(tmp_path / "repo.bundle")),
                 ("fetch", "-q", "origin"), ("checkout", "-q", "-b", "part", "origin/part")):
        git(*step, cwd=tmp_path / "repo")
    (tmp_path / "env.sh").write_text("")
    sync = tmp_path / "sync.sh"
    sync.write_text(_written("sync.sh"))
    env = {**_stubs(tmp_path, uv="true"), "HOME": str(tmp_path)}
    for _ in range(2):   # a second sync keeps it
        subprocess.run(["bash", str(sync)], cwd=tmp_path / "repo", env=env, check=True)
    repo = tmp_path / "repo"
    assert git("rev-parse", "origin/main", cwd=repo) == gh_main
    assert git("merge-base", "origin/main", "HEAD", cwd=repo)
    assert "refs/heads/main" not in git("for-each-ref", "--format=%(refname)", cwd=repo)
    env = {**_stubs(tmp_path / "failing", uv="exit 3"), "HOME": str(tmp_path)}
    assert subprocess.run(["bash", str(sync)], cwd=tmp_path / "repo", env=env).returncode == 3


def _record(tmp_path, *, authorize="exit 0", host="", rc="0", terminate="exit 0", detach=False,
            dirty=None, sg="echo sg-1", ip="echo 198.51.100.4", launch="echo i-1",
            state="echo running", tag="echo", revoke="exit 0", poll="exit 0", scp_fails="",
            env=None, dead_out=None, origin=True):
    """aws_record.sh in a temp repo on a branch, against fake aws, ssh, scp and curl. `host` is a
    case arm on ssh's last argument (the remote command), `poll` the answer to `test -f .rc`; once
    run.sh has started, `$T/started` exists (the poll phase). One log holds aws, ssh and scp calls
    in order; `$T/n` counts calls for a fake that answers differently over time."""
    import subprocess

    def git(*a):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=tmp_path / "r",
                       check=True, capture_output=True)
    (tmp_path / "r").mkdir()
    git("init", "-q", "-b", "main")
    git("commit", "-q", "--allow-empty", "-m", "a")
    if origin:
        git("init", "-q", "--bare", "-b", "main", str(tmp_path / "gh"))   # GitHub
        git("remote", "add", "origin", str(tmp_path / "gh"))
        git("push", "-q", "origin", "main")
        # GitHub's main moves on after the Mac's last fetch: only aws_record's fetch sees it (review)
        other = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(tmp_path / "gh2")]
        (tmp_path / "gh2").mkdir()
        for step in (("init", "-q"), ("remote", "add", "origin", str(tmp_path / "gh")),
                     ("fetch", "-q", "origin"), ("checkout", "-q", "-b", "main", "origin/main"),
                     ("commit", "-q", "--allow-empty", "-m", "merged elsewhere"),
                     ("push", "-q", "origin", "main")):
            subprocess.run([*other, *step], check=True, capture_output=True)
    git("commit", "-q", "--allow-empty", "-m", "local only")   # the Mac's main, not GitHub's
    git("checkout", "-q", "-b", "part")
    if detach:
        git("checkout", "-q", "--detach")
    if dirty == "untracked":
        (tmp_path / "r" / "new_test.py").write_text("")
    elif dirty == "tracked":
        (tmp_path / "r" / "a.txt").write_text("")
        git("add", "a.txt")
        git("commit", "-q", "-m", "b")
        (tmp_path / "r" / "a.txt").write_text("edited")
    T, calls = tmp_path, tmp_path / "calls"
    aws = f"""echo "aws $*" >> {calls}
case "$1 $2" in
  "ec2 describe-security-groups") {sg} ;;
  "ec2 authorize-security-group-ingress") {authorize} ;;
  "ec2 revoke-security-group-ingress") {revoke} ;;
  "ec2 describe-images") echo ami-1 ;;
  "ec2 run-instances") {launch} ;;
  "ec2 terminate-instances") {terminate} ;;
  "ec2 describe-instances") case "$*" in *State.Name*) {state} ;; *tag:Name*) {tag} ;; *) echo 192.0.2.7 ;; esac ;;
esac"""
    ssh = f"""echo "ssh ${{@: -1}}" >> {calls}
case "${{@: -1}}" in
  {host}
  '~/hours.sh') echo "0.10 h over 1 boots" ;;
  'test -f ~/record.log.rc') {poll} ;;
  'cat ~/record.log.rc') echo {rc} ;;
  *run.sh*) touch {T}/started ;;
  true|'cloud-init status --wait > /dev/null'|git*repo.bundle*) exit 0 ;;
  *) exit 1 ;;
esac"""
    scp = f"""echo "scp $*" >> {calls}
eval "t=\\${{$#}}"
case "$*" in {scp_fails or "NEVER"}) exit 1 ;; esac
echo copied > "$t" """
    sleep = f'echo "sleep $*" >> {calls}'   # logged, never waited: the poll's waits are seen
    run_env = {**_stubs(tmp_path, aws=aws, ssh=ssh, scp=scp, curl=ip, sleep=sleep),
               "AWS_WAIT_S": "0", "AWS_POLL_S": "0", **(env or {})}
    cmd = ["bash", str(ROOT / "scripts" / "aws_record.sh"), str(tmp_path / "out"),
           "f", "--lines", "a b", "--record"]
    if dead_out == "closed":   # stdout and stderr closed: each write fails
        cmd = ["bash", "-c", 'exec 1>&- 2>&-; exec "$@"', "_", *cmd]
    import signal

    def default_int():
        # audit 4: a suite started in the background (suite.py, a backgrounded push) hands its
        # children SIGINT ignored, and bash can't trap a signal ignored on entry: the INT cases
        # hung. The script under test starts as a foreground run of it would.
        signal.signal(signal.SIGINT, signal.SIG_DFL)
    if dead_out == "pipe":   # both into a pipe whose reader is gone (a `| tee` killed by Ctrl-C)
        import os
        r, w = os.pipe()
        os.close(r)
        try:
            p = subprocess.run(cmd, cwd=tmp_path / "r", env=run_env, stdout=w, stderr=w, timeout=60,
                               preexec_fn=default_int)
        finally:
            os.close(w)
    else:
        p = subprocess.run(cmd, cwd=tmp_path / "r", env=run_env, capture_output=True, text=True,
                           timeout=60, preexec_fn=default_int)
    return p, (calls.read_text() if calls.exists() else "")


def _count(tmp_path, name: str) -> str:
    """A fake's shell: the call number (1, 2, ...) of `name`, from a file under tmp_path."""
    f = tmp_path / f"n.{name}"
    return f'n=$(( $(cat {f} 2>/dev/null || echo 0) + 1 )); echo $n > {f}'


@pytest.mark.parametrize("ours", [True, False])
def test_a_record_that_fails_on_the_host_terminates_it_and_revokes_only_its_own_rule(tmp_path, ours):
    """Retro 1b-3d-1: aws_record.sh does the record's ~12 steps; whatever fails after the launch,
    the host's hours are kept, then it is terminated, and the ssh rule is revoked only if it added it."""
    p, log = _record(tmp_path, host="'cloud-init status --wait > /dev/null') exit 1 ;;",
                     authorize="exit 0" if ours else "echo InvalidPermission.Duplicate >&2; exit 254")
    assert p.returncode == 1, p.stderr
    lines = log.splitlines()
    term = lines.index("aws ec2 terminate-instances --region us-east-2 --instance-ids i-1 --output text")
    assert lines.index("ssh ~/hours.sh") < term   # the hours before the host is gone
    # audit 4: the rule opened and the rule revoked are this IP's port 22 only
    rule = "--protocol tcp --port 22 --cidr 198.51.100.4/32"
    assert [ln for ln in lines if "authorize-security-group-ingress" in ln][0].endswith(rule)
    revoke = [ln for ln in lines if "revoke-security-group-ingress" in ln]
    assert len(revoke) == ours and all(ln.endswith(rule) for ln in revoke)
    assert "--instance-initiated-shutdown-behavior terminate" in log   # its own timers end it too
    assert "DeleteOnTermination=true" in log   # the disk goes with the host (audit 4)
    # one tag per record (time and pid): a cut launch's lookup finds no other record's host
    assert re.search(r"Value=aai-record-\d{9,}-\d+\}", log)
    assert (tmp_path / "out" / "hours.txt").read_text().startswith("0.10 h")


@pytest.mark.parametrize("rc", ["0", "3"])
def test_a_record_returns_its_exit_and_brings_the_gate_back_only_when_it_passed(tmp_path, rc):
    """Review: only the failure path ran; a failed record could exit 0 and hand back main's gate."""
    p, log = _record(tmp_path, rc=rc)
    assert p.returncode == int(rc), p.stderr
    assert "scripts/mutation.py f --lines a\\ b --record" in log   # each argument kept whole
    # audit 3: run.sh's 600 min and the 620 min deadline (in seconds) were held by nothing
    assert "~/run.sh ~/record.log 600 uv run" in log
    assert "run.sh limit 600 min, deadline 37200 s" in p.stdout
    assert (tmp_path / "out" / "gate.json").exists() is (rc == "0")
    assert ("aws_record: mutation.py exit 3;" in p.stderr) is (rc == "3")
    assert "aws ec2 terminate-instances" in log
    heads = subprocess.run(["git", "bundle", "list-heads", str(tmp_path / "out" / "repo.bundle")],
                           capture_output=True, text=True, check=True).stdout
    # round 2 (1b-3d-1): main was untested; retro 1b-3d-2-mutants: GitHub's main, never the Mac's
    gh_main = subprocess.run(["git", "-C", str(tmp_path / "gh"), "rev-parse", "main"],
                             capture_output=True, text=True, check=True).stdout.strip()
    assert f"{gh_main} refs/remotes/origin/main" in heads and "refs/heads/part" in heads
    assert "refs/heads/main" not in heads


@pytest.mark.parametrize("case, kw, said, code", [
    ("refused rule", {"authorize": "echo UnauthorizedOperation >&2; exit 254"},
     "aws_record: the ssh rule for 198.51.100.4 was refused", 1),
    ("detached", {"detach": True}, "aws_record: a detached HEAD: check out a branch first", 2),
    ("edited file", {"dirty": "tracked"}, "aws_record: uncommitted edits would not reach the host: commit first", 2),
    ("untracked file", {"dirty": "untracked"}, "aws_record: uncommitted edits would not reach the host", 2),
    ("no group", {"sg": "echo None"}, "aws_record: no security group analystai-ssh in us-east-2", 2),
    ("no IPv4", {"ip": "echo '<html>'"}, "aws_record: checkip gave no IPv4: '<html>'", 2),
    ("no origin", {"origin": False},
     "aws_record: can't fetch origin/main (git's error above): the host's base would be stale", 2),
])
def test_a_record_that_cant_run_spends_nothing(tmp_path, case, kw, said, code):
    """Post-green audit: the dirty-tree refusal let an untracked new test through, and with the
    group, IPv4 and detached refusals was tested by nothing."""
    p, log = _record(tmp_path, **kw)
    assert p.returncode == code and said in p.stderr, (case, p.stderr)
    assert "run-instances" not in log and "terminate" not in log


# post-green audit: each way the poll ends early, and what an abort keeps (the log comes back)
@pytest.mark.parametrize("case, kw, said", [
    ("deadline", {"poll": "exit 1", "env": {"AWS_DEADLINE_S": "0"}}, "aws_record: past the deadline, 0 s"),
    ("misses", {"poll": "exit 1", "host": "true) [ -e {T}/started ] && exit 1 || exit 0 ;;"},
     "aws_record: 10 polls without ssh to 192.0.2.7"),
    ("stopped", {"poll": "exit 1", "state": "echo stopped"}, "aws_record: the host is stopped, no result"),
])
def test_a_poll_that_ends_early_keeps_the_log_and_ends_the_host(tmp_path, case, kw, said):
    if "{T}" in kw.get("host", ""):
        kw = {**kw, "host": kw["host"].replace("{T}", str(tmp_path))}
    p, log = _record(tmp_path, **kw)
    assert p.returncode == 1 and said in p.stderr, (case, p.stderr)
    assert (tmp_path / "out" / "record.log").read_text() == "copied\n"
    lines = log.splitlines()
    if case == "misses":   # audit 3: 10 in a row, not 11; audit 4: a poll's wait between each
        started = next(i for i, ln in enumerate(lines) if "run.sh" in ln)
        assert lines[started:].count("ssh true") == 10
        assert lines[started:].count("sleep 0") == 9
    copy = next(i for i, ln in enumerate(lines) if ln.startswith("scp") and "record.log" in ln)
    assert copy < lines.index("aws ec2 terminate-instances --region us-east-2 --instance-ids i-1 --output text")


@pytest.mark.parametrize("unread", ["exit 255", "exit 0", "echo None; exit 0"])
def test_one_unread_state_is_no_stop(tmp_path, unread):
    """Post-green audit (major): one failed describe-instances (a throttle) read `unknown` and ended
    an hours-long record. The state gets three tries; only a definite one stops the run. Audit 3:
    an empty answer, or aws's `None`, is no state either."""
    state = _count(tmp_path, "state") + f'; [ "$n" -le 3 ] && {{ {unread}; }}; echo running'   # one poll's 3 tries
    poll = _count(tmp_path, "poll") + '; [ "$n" -ge 2 ]'
    p, log = _record(tmp_path, state=state, poll=poll)
    assert p.returncode == 0, p.stderr
    assert log.count("State.Name") == 3


@pytest.mark.parametrize("first, second, code", [("TERM", "TERM", 143), ("TERM", "HUP", 143),
                                                 ("HUP", "TERM", 129), ("TERM", "INT", 143),
                                                 ("INT", "TERM", 130)])
def test_a_signal_mid_run_still_ends_the_host_once(tmp_path, first, second, code):
    """Post-green audit: the INT/TERM traps were tested by nothing. TERM, as a background launch
    may ignore INT. Cleanup ignores a second signal, so terminate and revoke both run. Round 2
    (major): HUP had no trap and wasn't ignored in cleanup, so Ctrl-C then closing the terminal
    left the host billing; and cleanup runs once (its exit re-entered it without `trap - EXIT`)."""
    p, log = _record(tmp_path, poll=f"kill -{first} $PPID; exit 1",   # and a second in cleanup
                     host=f"'~/hours.sh') kill -{second} $PPID; echo 0.10 h ;;")
    assert p.returncode == code, p.stderr
    assert log.count("aws ec2 terminate-instances --region us-east-2 --instance-ids i-1") == 1
    assert log.count("revoke-security-group-ingress") == 1
    assert (tmp_path / "out" / "record.log").exists()


def test_a_record_without_mutation_args_is_refused(tmp_path):
    """Post-green audit round 2: the usage guard survived every test."""
    env = _stubs(tmp_path, aws=f"echo aws >> {tmp_path}/calls")
    p = subprocess.run(["bash", str(ROOT / "scripts" / "aws_record.sh"), str(tmp_path / "out")],
                       cwd=ROOT, env=env, capture_output=True, text=True, timeout=30)
    assert p.returncode == 2 and "usage: aws_record.sh <out-dir> <mutation.py args...>" in p.stderr
    assert not (tmp_path / "calls").exists()


def test_a_good_poll_resets_the_missed_ones(tmp_path):
    """Post-green audit round 2: misses that never reset (10 in all, not in a row, ended the run)
    survived every test. Here ssh fails 9 polls in 10 and the record still ends on its result."""
    up = _count(tmp_path, "up") + '; [ $((n % 10)) -eq 0 ]'
    p, _ = _record(tmp_path, poll=_count(tmp_path, "poll") + '; [ "$n" -ge 25 ]',
                   host=f"true) [ -e {tmp_path}/started ] || exit 0; {up} ;;")
    assert p.returncode == 0, p.stderr


@pytest.mark.parametrize("case, kw, said", [
    ("no ssh", {"host": "true) exit 1 ;;"}, "aws_record: ssh never came up on 192.0.2.7"),
    ("install", {"host": "git*repo.bundle*) exit 1 ;;"}, "aws_record: the host's install failed ("),
    ("empty rc", {"rc": "''"}, "aws_record: the record wrote no exit code (''"),
    ("hours", {"host": "'~/hours.sh') exit 1 ;;", "rc": "3"}, "aws_record: the host's hours unread ("),
    ("log", {"poll": "exit 1", "state": "echo stopped", "scp_fails": "*record.log*"},
     "aws_record: the record's log could not be copied back"),
])
def test_each_failure_on_the_host_is_said_and_the_host_ended(tmp_path, case, kw, said):
    p, log = _record(tmp_path, **kw)
    assert p.returncode != 0 and said in p.stderr, (case, p.stderr)
    assert "aws ec2 terminate-instances --region us-east-2 --instance-ids i-1" in log
    if case == "install":
        assert (tmp_path / "out" / "sync.log").exists()


def test_a_cut_launch_is_found_by_its_tag_and_ended(tmp_path):
    p, log = _record(tmp_path, launch="exit 1", tag="echo i-9")
    assert p.returncode != 0
    assert "tag:Name,Values=aai-record-" in log
    assert "aws ec2 terminate-instances --region us-east-2 --instance-ids i-9" in log


def test_a_host_still_booting_is_waited_for(tmp_path):
    """Audit 4: ssh's 60 tries while the host boots were held by nothing (one try passed)."""
    up = _count(tmp_path, "up") + '; [ "$n" -ge 5 ]'
    p, log = _record(tmp_path, host=f"true) [ -e {tmp_path}/started ] && exit 0; {up} ;;",
                     env={"AWS_WAIT_S": "7"})
    assert p.returncode == 0, p.stderr
    # retro 1b-3d-1's last check: a wait between each failed try, never a busy loop
    boot = log.split("ssh true", 1)[1].split("cloud-init", 1)[0]
    assert boot.count("sleep 7") == 4, boot


def test_a_launch_ssh_that_fails_still_brings_the_log_back(tmp_path):
    """Audit 4: `started` was set only after run.sh's ssh returned 0, so a run.sh launched but its
    ssh cut lost record.log on the abort."""
    p, log = _record(tmp_path, host=f"*run.sh*) touch {tmp_path}/started; exit 255 ;;")
    assert p.returncode != 0
    assert (tmp_path / "out" / "record.log").read_text() == "copied\n"
    # retro 1b-3d-1's last check: the host still ended and its rule revoked, once each
    assert log.count("aws ec2 terminate-instances --region us-east-2 --instance-ids i-1") == 1, log
    assert log.count("aws ec2 revoke-security-group-ingress") == 1, log


def test_a_cut_launch_the_tag_cant_find_terminates_nothing(tmp_path):
    """Audit 3: the tag lookup's `None` (aws text for no match) was never driven."""
    p, log = _record(tmp_path, launch="exit 1", tag="echo None")
    assert p.returncode == 1 and "terminate-instances" not in log and "BY HAND" not in p.stderr


@pytest.mark.parametrize("dead_out", ["pipe", "closed"])
def test_a_dead_output_still_ends_the_host_and_its_rule(tmp_path, dead_out):
    """Audit 3 (major): cleanup ran under `set -e` with SIGPIPE at its default, so one message to a
    dead `| tee` (killed by the same Ctrl-C) or a closed terminal ended it before the terminate or
    the revoke: the host billed on, the ssh rule stayed open. Every write here fails."""
    p, log = _record(tmp_path, dead_out=dead_out)
    assert p.returncode != 0
    assert log.count("aws ec2 terminate-instances --region us-east-2 --instance-ids i-1") == 1
    assert log.count("revoke-security-group-ingress") == 1


def test_a_failed_revoke_is_said_and_fails_the_run(tmp_path):
    p, _ = _record(tmp_path, revoke="exit 255")
    assert p.returncode == 1 and "aws_record: REVOKE the ssh rule for 198.51.100.4 in sg-1 BY HAND" in p.stderr


def test_every_message_aws_record_says_is_a_test_here():
    """Post-green audit of PR #70 (P58-136 recurring): the review round's minor fixes added guards
    to aws_record.sh with no test, and 8 of 8 blind holdouts survived. Every message the script
    says on stderr names its path; each one's opening words (up to the first variable) must be in
    this file, so a new guard that says something and has no test fails here. It reads messages
    only: a silent guard (a trap, a counter, an argument) needs its own test (round 2: 7 of 8
    holdouts were silent ones). A presence check: the tests that hold the words drive the path."""
    import re
    script = (ROOT / "scripts" / "aws_record.sh").read_text()
    here = Path(__file__).read_text()
    said = {m.group(1) for ln in script.splitlines() if ">&2" in ln
            for m in re.finditer(r'"((?:aws_record|usage): [^"$]*)', ln)}
    assert len(said) >= 13, "no vacuous pass: the script's stderr messages are read"
    assert any(s.startswith("usage: ") for s in said)
    assert sorted(s for s in said if s.rstrip() not in here) == []


def test_a_failed_terminate_is_said_and_fails_the_run(tmp_path):
    p, _ = _record(tmp_path, terminate="exit 255")
    assert p.returncode == 1 and "aws_record: TERMINATE i-1 BY HAND" in p.stderr


def test_the_host_runs_containers_that_survive_a_stop():
    runs = [ln for ln in HOST.splitlines() if ln.startswith("docker run")]
    assert len(runs) == 4 and all("--restart unless-stopped" in r for r in runs)


@pytest.mark.parametrize("code", [0, 7])
def test_a_remote_run_returns_at_once_and_arms_the_stop_timer(tmp_path, code):
    """Retro 1b-v-2: `ssh host 'nohup cmd > log 2>&1 &'` held the ssh session 48 min: the job kept
    the session's stdin. run.sh detaches all three (stdin from /dev/null), records the exit code in
    <log>.rc (wait on that, never a line in the log) and arms the stop: +<limit> while it runs, +15
    when it ends, the user's "stop it if nothing is due in ~15 min" as a timer on the host itself."""
    import subprocess
    import sys
    import time
    run = tmp_path / "run.sh"
    run.write_text(_written("run.sh"))
    calls = tmp_path / "shutdown.calls"
    env = _stubs(tmp_path, shutdown=f'echo "$*" >> {calls}')
    log = tmp_path / "job.log"
    # the job ends only once the launch has returned (the test then releases it): a launch that
    # waits for the job never returns. Order, not a time bound: 1.5 s and then 4 s bounds both
    # flaked under load (1b-3d-1 retro, its third audit)
    release = tmp_path / "release"
    probe = (f"import os,sys,time\nfor _ in range(600):\n    if os.path.exists({str(release)!r}): break\n"
             "    time.sleep(0.05)\n"
             "print('stdin is /dev/null:', os.fstat(0).st_rdev == os.stat('/dev/null').st_rdev)\n"
             f"sys.exit({code})")
    # stdin held open, as ssh's channel is: the launch must not wait on it
    p = subprocess.Popen(["bash", str(run), str(log), "60", sys.executable, "-c", probe],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
    try:
        out, _ = p.communicate(timeout=20)   # both pipes: a job holding either holds ssh
    except subprocess.TimeoutExpired:
        release.touch()
        p.kill()
        raise AssertionError("the launch waited for the job") from None
    rc = log.with_name(log.name + ".rc")
    assert not rc.exists(), "the job ended before its release"
    release.touch()
    for _ in range(200):
        if rc.exists() and rc.read_text().strip():
            break
        time.sleep(0.1)
    assert rc.read_text().strip() == str(code)
    assert "stdin is /dev/null: True" in log.read_text()
    assert calls.read_text().splitlines() == ["-c", "-h +60", "-h +15"], out


def test_a_polled_rc_is_never_read_empty(tmp_path):
    """Retro 1b-3d-1, its second audit: `echo $rc > <log>.rc` creates the file, then writes it, so
    a poll between the two (`test -f`, then `cat`) read it empty: "no exit code", and the record
    lost. The code goes to a temp file renamed into place. A slow `mv` holds the window open: the
    poll sees no .rc, then the whole one, never an empty one."""
    import subprocess
    import sys
    import time
    run = tmp_path / "run.sh"
    run.write_text(_written("run.sh"))
    moved = tmp_path / "mv.used"
    env = _stubs(tmp_path, shutdown=":", mv=f'touch {moved}; sleep 1; exec /bin/mv "$@"')
    log = tmp_path / "job.log"
    subprocess.run(["bash", str(run), str(log), "60", sys.executable, "-c", "raise SystemExit(3)"],
                   env=env, check=True, stdin=subprocess.DEVNULL, capture_output=True)
    rc, seen = log.with_name(log.name + ".rc"), []
    for _ in range(300):
        if rc.exists():
            seen.append(rc.read_text())
            if seen[-1].strip():
                break
        time.sleep(0.01)
    assert moved.exists(), "the .rc was written in place, not renamed into it"
    assert seen and all(s.strip() == "3" for s in seen), seen


def test_a_stopped_run_records_a_failure_and_a_second_run_waits(tmp_path):
    """The host's own stop (or a kill) SIGTERMs the job: its .rc must never read 0. While it runs,
    a second run.sh is refused (its timer would stop the host under the first).
    Nightly fix: the signal went as soon as pgrep saw the process, on a loaded runner before
    run.sh's traps existed, so bash died on the default action and wrote no .rc. A `bash` shim
    makes that slow start certain; the test signals once the job's own command runs (after the
    traps). A host stop in a launch's first milliseconds isn't a real case: run.sh is unchanged."""
    import os
    import signal
    import subprocess
    import time
    run = tmp_path / "run.sh"
    run.write_text(_written("run.sh"))
    used = tmp_path / "shim.used"   # run.sh relaunching by an absolute path would skip the shim
    env = _stubs(tmp_path, shutdown=":",
                 bash=f'[ "$2" = --inner ] && {{ touch {used}; sleep 2; }}; exec /bin/bash "$@"')
    log = tmp_path / "job.log"
    subprocess.run(["bash", str(run), str(log), "60", "sleep", "30"], env=env, check=True,
                   stdin=subprocess.DEVNULL, capture_output=True)
    second = subprocess.run(["bash", str(run), str(tmp_path / "b.log"), "60", "true"], env=env,
                            stdin=subprocess.DEVNULL, capture_output=True, text=True)
    assert second.returncode == 2 and "a run is going" in second.stderr
    found = subprocess.run(["pgrep", "-f", f"{run} --inner"], capture_output=True, text=True).stdout.split()
    assert len(found) == 1, f"one job running after run.sh started one, found {found}"
    assert used.exists(), "the job started without the slow-start shim"
    pid = int(found[0])
    # the job's own command runs only after run.sh's traps: signal then, never at first sight
    # (anchored: the job's own bash has `sleep 30` in its arguments)
    for _ in range(300):
        if subprocess.run(["pgrep", "-P", str(pid), "-f", "^sleep 30$"], capture_output=True).returncode == 0:
            break
        time.sleep(0.1)
    else:
        pytest.fail("the job's command never started in 30 s")
    # the job and its child, as a shutdown does (not killpg: without setsid, as on macOS, the group is pytest's)
    os.kill(pid, signal.SIGTERM)
    subprocess.run(["pkill", "-TERM", "-P", str(pid)])
    rc = log.with_name(log.name + ".rc")
    for _ in range(100):
        if rc.exists() and rc.read_text().strip():
            break
        time.sleep(0.1)
    assert rc.read_text().strip() not in ("", "0")


def test_the_host_keeps_a_stop_timer_and_its_boots():
    assert "@reboot root /usr/sbin/shutdown -h +" in HOST   # a stopped host's next start, too
    assert "mkdir -p /var/log/journal" in HOST   # hours.sh reads past boots: journald must keep them


def test_a_run_without_minutes_keeps_the_hosts_timer(tmp_path):
    """`run.sh log uv run pytest` (no limit) would cancel the boot's +600 and arm nothing."""
    import subprocess
    run = tmp_path / "run.sh"
    run.write_text(_written("run.sh"))
    calls = tmp_path / "shutdown.calls"
    env = _stubs(tmp_path, shutdown=f'echo "$*" >> {calls}')
    p = subprocess.run(["bash", str(run), str(tmp_path / "x.log"), "uv", "run", "pytest"],
                       capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL)
    assert p.returncode == 2 and "usage: run.sh" in p.stderr
    assert not calls.exists()


def test_a_run_finds_uv_over_a_bare_ssh_and_a_missing_command_keeps_the_timer(tmp_path):
    """Retro 1b-3b-2-3: `ssh host '~/run.sh log 240 taskset -c 0-3 uv run ...'` found no uv (a
    non-login shell's PATH lacks ~/.local/bin), and the failed job's exit re-armed the host to
    stop in 15 min while a 3-hour record was due. run.sh puts ~/.local/bin on PATH, and refuses
    a command it can't find before it touches the timer."""
    import os
    import subprocess
    import time
    run = tmp_path / "run.sh"
    run.write_text(_written("run.sh"))
    calls = tmp_path / "shutdown.calls"
    env = _stubs(tmp_path, shutdown=f'echo "$*" >> {calls}')
    env["PATH"] = f"{tmp_path / 'bin'}:/usr/bin:/bin"   # no ~/.local/bin, as over a bare ssh
    env["HOME"] = str(tmp_path)
    (local := tmp_path / ".local" / "bin").mkdir(parents=True)
    (local / "uvx_probe").write_text("#!/bin/bash\necho found\n")
    (local / "uvx_probe").chmod(0o755)
    log = tmp_path / "job.log"
    subprocess.run(["bash", str(run), str(log), "60", "uvx_probe"], env=env, check=True,
                   stdin=subprocess.DEVNULL, capture_output=True)
    rc = log.with_name(log.name + ".rc")
    for _ in range(100):
        if rc.exists() and rc.read_text().strip():
            break
        time.sleep(0.1)
    assert rc.read_text().strip() == "0" and "found" in log.read_text()
    os.remove(calls)
    p = subprocess.run(["bash", str(run), str(tmp_path / "x.log"), "60", "no_such_cmd", "x"],
                       env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    assert p.returncode == 2 and "no_such_cmd" in p.stderr
    assert not calls.exists()
    # the branch's test review: the retro's own command was `taskset -c 0-3 uv run ...`; the
    # check reads the command a wrapper runs, not the wrapper
    (tmp_path / "bin" / "taskset").write_text('#!/bin/bash\nshift 2; exec "$@"\n')
    (tmp_path / "bin" / "taskset").chmod(0o755)
    for wrapped in (["taskset", "-c", "0-3", "no_such_cmd"], ["env", "no_such_cmd"],
                    ["nice", "taskset", "-c", "0-3", "no_such_cmd"]):
        p = subprocess.run(["bash", str(run), str(tmp_path / "w.log"), "60", *wrapped], env=env,
                           capture_output=True, text=True, stdin=subprocess.DEVNULL)
        assert p.returncode == 2 and "no_such_cmd" in p.stderr, wrapped
    assert not calls.exists()


def _aws_stub(tmp_path, sg: str, perms: list[dict]) -> str:
    """A stubbed `aws`: the group's id, its IpPermissions as JSON, and any other call logged."""
    import json
    return (f'case "$*" in *GroupId*) echo {sg} ;; *IpPermissions*) echo \'{json.dumps(perms)}\' ;; '
            '*) echo "aws $*" >> ' + str(tmp_path / "aws.calls") + ' ;; esac')


def test_the_ssh_check_reads_any_rule_that_lets_this_ip_in_and_a_missing_group(tmp_path):
    """The branch's silent-failure hunt: an exact '$ip/32' match read a wider rule (a /16, every
    port, every protocol) as 'not allowed' and printed a revoke for the rule that works; with no
    group named analystai-ssh, the next call failed on the group id 'None'."""
    import subprocess
    script = ROOT / "scripts" / "aws_ip.sh"
    for n, rule in enumerate([
            {"IpProtocol": "tcp", "FromPort": 22, "ToPort": 22, "IpRanges": [{"CidrIp": "73.1.0.0/16"}]},
            {"IpProtocol": "tcp", "FromPort": 0, "ToPort": 65535, "IpRanges": [{"CidrIp": "73.1.1.1/32"}]},
            {"IpProtocol": "-1", "IpRanges": [{"CidrIp": "0.0.0.0/0"}]}]):
        env = _stubs(tmp_path / str(n), curl="echo 73.1.1.1", aws=_aws_stub(tmp_path, "sg-1", [rule]))
        p = subprocess.run(["bash", str(script)], capture_output=True, text=True, env=env)
        assert p.returncode == 0 and "allowed from 73.1.1.1" in p.stdout, (rule, p.stdout, p.stderr)
    # a rule for another port is not ssh: neither allowed nor revoked
    other = {"IpProtocol": "tcp", "FromPort": 443, "ToPort": 443, "IpRanges": [{"CidrIp": "9.9.9.9/32"}]}
    env = _stubs(tmp_path / "other", curl="echo 73.1.1.1", aws=_aws_stub(tmp_path, "sg-1", [other]))
    p = subprocess.run(["bash", str(script)], capture_output=True, text=True, env=env)
    assert p.returncode == 1 and "revoke" not in p.stdout and "--cidr 73.1.1.1/32" in p.stdout
    env = _stubs(tmp_path / "none", curl="echo 73.1.1.1", aws=_aws_stub(tmp_path, "None", []))
    p = subprocess.run(["bash", str(script)], capture_output=True, text=True, env=env)
    assert p.returncode == 2 and "no security group analystai-ssh" in p.stderr
    assert not (tmp_path / "aws.calls").exists()


def test_the_ssh_check_says_whether_this_machines_ip_is_allowed_and_how_to_swap_it(tmp_path):
    """Retro 1b-3b-2-3: from home the host's ssh timed out (the group allowed the office IP), read
    as the host being down. aws_ip.sh says which, and prints the swap, never runs it (each AWS
    change is the user's to confirm)."""
    import subprocess
    script = ROOT / "scripts" / "aws_ip.sh"
    aws = _aws_stub(tmp_path, "sg-1", [{"IpProtocol": "tcp", "FromPort": 22, "ToPort": 22,
                                         "IpRanges": [{"CidrIp": "73.1.1.1/32"}]}])
    for ip, rc in [("73.1.1.1", 0), ("108.2.2.2", 1)]:
        env = _stubs(tmp_path / ip, curl=f"echo {ip}", aws=aws)
        p = subprocess.run(["bash", str(script)], capture_output=True, text=True, env=env)
        assert p.returncode == rc, p.stderr
        if rc:
            assert "authorize-security-group-ingress --region us-east-2 --group-id sg-1 " \
                   "--protocol tcp --port 22 --cidr 108.2.2.2/32" in p.stdout
            assert "revoke-security-group-ingress --region us-east-2 --group-id sg-1 " \
                   "--protocol tcp --port 22 --cidr 73.1.1.1/32" in p.stdout
        else:
            assert "allowed from 73.1.1.1" in p.stdout
    assert not (tmp_path / "aws.calls").exists()   # it read the group, changed nothing
    # the branch's security review: a captive portal's or proxy's reply is never pasted into a
    # command the user is asked to run (it could open port 22 to 0.0.0.0/0)
    for reply in ["1.2.3.4/32 --cidr 0.0.0.0/0 #", "<html>login</html>", ""]:
        env = _stubs(tmp_path / f"bad{len(reply)}", curl=f"echo '{reply}'", aws=aws)
        p = subprocess.run(["bash", str(script)], capture_output=True, text=True, env=env)
        assert p.returncode == 2 and "authorize" not in p.stdout, (reply, p.stdout)


def test_the_host_reports_its_hours_from_its_boots(tmp_path):
    import json
    import subprocess
    boots = [{"first_entry": 0, "last_entry": 3_600_000_000},   # µs: an hour, then a stop, an hour
             {"first_entry": 10**10, "last_entry": 10**10 + 3_600_000_000}]
    hours = tmp_path / "hours.sh"
    hours.write_text(_written("hours.sh"))
    for kind, said in [("m6a.xlarge", "2.00 h over 2 boots, ~$0.35 at m6a.xlarge's $0.1728/h"),
                       # retro 1b-3b-2-3: a flat $0.35/h told the user ~$3.96 for an m6a.xlarge's ~$2
                       ("m6a.2xlarge", "2.00 h over 2 boots, ~$0.69 at m6a.2xlarge's $0.3456/h"),
                       ("x9.huge", "2.00 h over 2 boots; no price kept for x9.huge"),
                       # the branch's silent-failure hunt: a failed metadata read (curl -f's exit
                       # 22) is said as such, never as an unknown type named by a 401 body
                       ("", "2.00 h over 2 boots; the instance type was unreadable")]:
        curl = f"echo {kind}" if kind else "exit 22"
        env = _stubs(tmp_path / (kind or "none"), journalctl=f"echo '{json.dumps(boots)}'", curl=curl)
        out = subprocess.run(["bash", str(hours)], capture_output=True, text=True, env=env,
                             check=True).stdout
        assert out.startswith(said), out
