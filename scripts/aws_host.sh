#!/bin/bash
# The AWS test host, as CI's backend job is (1b-v-2; memory "project_aws_runner"): EC2 user-data
# for Ubuntu 24.04 (m6a.2xlarge; run tests under `taskset -c 0-3`, CI's 4 vCPUs). It installs what
# CI's runner has, starts CI's four databases on CI's images and ports, and writes ~/env.sh (CI's
# TEST_*_URL), ~/sync.sh (CI's install step), ~/run.sh and ~/hours.sh. tests/test_aws_host.py holds
# it to ci.yml: m2's MySQL collation and 1b-v-2's missing `--extra dev` were each a host that wasn't CI's.
#
#   aws ec2 run-instances ... --instance-initiated-shutdown-behavior stop --user-data file://scripts/aws_host.sh
#   # then: `git fetch origin main && git bundle create repo.bundle <branch> refs/remotes/origin/main`,
#   # scp it to ~/repo.bundle, `git clone -b <branch> repo.bundle repo && cd repo && bash ~/sync.sh && source ~/env.sh`
#   ssh host 'cd repo && ~/run.sh ~/suite.log 120 uv run pytest ...'   # returns at once; wait on ~/suite.log.rc
#   ssh host '~/hours.sh'   # before terminating: the host's running hours, from its boots
#   bash scripts/aws_ip.sh  # (on the Mac) an ssh that times out: is this IP the one allowed?
#   bash scripts/aws_record.sh <out> <mutation.py args>   # a whole record: launch to terminate
# Never copy .env here: the tests need only ENCRYPTION_KEY=x (set in env.sh).
shutdown -h +600   # the first boot's safety net; each run.sh re-arms its own
# every later boot too: a scheduled stop lives in /run and dies with the host, user-data runs once
echo '@reboot root /usr/sbin/shutdown -h +60' > /etc/cron.d/stop-after-boot
mkdir -p /var/log/journal && systemctl restart systemd-journald   # boots kept across stops (hours.sh)
export DEBIAN_FRONTEND=noninteractive
apt-get update -q && apt-get install -yq docker.io git build-essential curl unixodbc jq
curl -sSL https://packages.microsoft.com/config/ubuntu/24.04/packages-microsoft-prod.deb -o /tmp/ms.deb \
  && dpkg -i /tmp/ms.deb && apt-get update -q && ACCEPT_EULA=Y apt-get install -yq msodbcsql18
usermod -aG docker ubuntu
PW="Aai-$(tr -d - < /proc/sys/kernel/random/uuid)x"   # per host, never a literal (as CI's)
# --restart: a stopped host's next start brings the databases back (user-data runs once)
docker run -d --restart unless-stopped --name pg -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=analystai_eval -p 5432:5432 postgres:16
docker run -d --restart unless-stopped --name mysql -e MYSQL_ROOT_PASSWORD=mysql -e MYSQL_DATABASE=analystai_eval -p 3306:3306 mysql:8.4
docker run -d --restart unless-stopped --name mariadb -e MARIADB_ROOT_PASSWORD=mariadb -p 3307:3306 mariadb:11.4
docker run -d --restart unless-stopped --name mssql -e ACCEPT_EULA=Y -e MSSQL_SA_PASSWORD="$PW" -p 1433:1433 mcr.microsoft.com/mssql/server:2022-CU27-GDR2-ubuntu-22.04
cat > /home/ubuntu/env.sh <<EOF
export PATH=\$HOME/.local/bin:\$PATH ENCRYPTION_KEY=x
export TEST_PG_URL=postgresql+psycopg://postgres:postgres@localhost:5432/analystai_eval
export TEST_MYSQL_URL=mysql+pymysql://root:mysql@127.0.0.1:3306/analystai_eval
export TEST_MARIADB_URL=mariadb+pymysql://root:mariadb@127.0.0.1:3307/analystai_eval
export TEST_MSSQL_URL='mssql+pyodbc://sa:$PW@127.0.0.1:1433/analystai_eval?driver=ODBC+Driver+18+for+SQL+Server&TrustServerCertificate=yes'
export TEST_MSSQL_READER_URL='mssql://aai_reader:$PW@127.0.0.1:1433/analystai_eval?TrustServerCertificate=yes'
export TEST_MSSQL_WRITER_URL='mssql://aai_writer:$PW@127.0.0.1:1433/analystai_eval?TrustServerCertificate=yes'
EOF
cat > /home/ubuntu/sync.sh <<'EOF'
set -e   # a failed install fails the sync, never a record in a broken env (review)
source ~/env.sh
uv sync --frozen --extra dev
# the base: the bundle's origin/main, fetched from GitHub on the Mac (a clone maps only its
# branches; the Mac's local main went stale: D1-59)
git fetch -q ~/repo.bundle +refs/remotes/origin/main:refs/remotes/origin/main
EOF
cat > /home/ubuntu/run.sh <<'EOF'
#!/bin/bash
# run.sh <log> <limit-min> <cmd...>: runs cmd detached from the caller (retro 1b-v-2: a job that kept
# ssh's stdin held the session 48 min), its exit code to <log>.rc (wait on that file, never a line
# in the log: a crash prints none). The host stops itself: +<limit> while it runs, +15 when it ends
# (the user's "stop it if nothing is due in ~15 min"; the next run cancels and re-arms it).
# One run at a time: a second's timer would stop the host under the first.
# a bare `ssh host '~/run.sh ...'` is no login shell: uv's ~/.local/bin isn't on its PATH (retro
# 1b-3b-2-3: the job died at "uv: not found" and its exit armed the 15-min stop under a 3 h record)
export PATH="$HOME/.local/bin:$PATH"
if [ "$1" = --inner ]; then
  log=$2; shift 3
  # a stop or kill is a failure: without this, the EXIT trap saw $? = 0 for a SIGTERMed suite
  trap 'exit 143' TERM INT HUP
  # .rc last: whoever waits on it finds the host's timer already armed. Renamed into place: a
  # poll between create and write read it empty (retro 1b-3d-1, second audit)
  trap 'rc=$?; sudo shutdown -h +15; echo $rc > "$log.rc.tmp"; mv "$log.rc.tmp" "$log.rc"' EXIT
  "$@"
  exit
fi
log=$1; limit=$2
# a limit that isn't minutes would cancel the stop timer and arm none
[[ $limit =~ ^[0-9]+$ ]] || { echo "usage: run.sh <log> <limit-min> <cmd...>" >&2; exit 2; }
if pgrep -f -- "$0 --inner" > /dev/null; then
  echo "run.sh: a run is going: wait for its .rc" >&2; exit 2
fi
# before the timer: a command that can't start would leave the host stopping in 15 min
# (the command a wrapper runs: the retro's was `taskset -c 0-3 uv run ...`)
c=("${@:3}")
while :; do
  case ${c[0]:-} in env|nice) c=("${c[@]:1}") ;; taskset) c=("${c[@]:3}") ;; *) break ;; esac
done
command -v "${c[0]:-}" > /dev/null || { echo "run.sh: no command ${c[0]:-} on PATH" >&2; exit 2; }
rm -f "$log.rc"
sudo shutdown -c 2>/dev/null; sudo shutdown -h +"$limit"
nohup $(command -v setsid) bash "$0" --inner "$@" > "$log" 2>&1 < /dev/null &
echo "started: $log (exit code to $log.rc)"
EOF
cat > /home/ubuntu/hours.sh <<'EOF'
#!/bin/bash
# The host's running hours over all its boots (per-second billing; disk while stopped not counted),
# priced by its instance type (IMDSv2; us-east-2 on-demand Linux list prices, unchecked since 2024:
# the bill is the truth; retro 1b-3b-2-3, a flat $0.35/h doubled an m6a.xlarge's cost)
# curl -f: a failed read (a 401 body) is no type; it's said as unreadable
tok=$(curl -fsX PUT http://169.254.169.254/latest/api/token -H "X-aws-ec2-metadata-token-ttl-seconds: 60") \
  && KIND=$(curl -fs -H "X-aws-ec2-metadata-token: $tok" http://169.254.169.254/latest/meta-data/instance-type) \
  || KIND=""
export KIND
journalctl --list-boots -o json | python3 -c 'import json, os, sys
b = json.load(sys.stdin); h = sum(x["last_entry"] - x["first_entry"] for x in b) / 3.6e9
kind = os.environ["KIND"]
rate = {"m6a.xlarge": 0.1728, "m6a.2xlarge": 0.3456, "m7i.2xlarge": 0.4032}.get(kind)
print(f"{h:.2f} h over {len(b)} boots" + (f", ~${h * rate:.2f} at {kind}\x27s ${rate}/h (EBS while "
      "stopped not counted)" if rate else f"; no price kept for {kind}" if kind
      else "; the instance type was unreadable"))'
EOF
chmod +x /home/ubuntu/run.sh /home/ubuntu/hours.sh
chown ubuntu /home/ubuntu/env.sh /home/ubuntu/sync.sh /home/ubuntu/run.sh /home/ubuntu/hours.sh
sudo -u ubuntu bash -c 'curl -LsSf https://astral.sh/uv/install.sh | sh'
touch /home/ubuntu/READY
