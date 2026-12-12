#!/bin/bash
# The AWS test host, as CI's backend job is (1b-v-2; memory "project_aws_runner"): EC2 user-data
# for Ubuntu 24.04 (m6a.2xlarge; run tests under `taskset -c 0-3`, CI's 4 vCPUs). It installs what
# CI's runner has, starts CI's four databases on CI's images and ports, and writes ~/env.sh (CI's
# TEST_*_URL) and ~/sync.sh (CI's install step). tests/test_aws_host.py holds it to ci.yml: m2's
# MySQL collation and 1b-v-2's missing `--extra dev` were each a host that wasn't CI's.
#
#   aws ec2 run-instances ... --instance-initiated-shutdown-behavior stop --user-data file://scripts/aws_host.sh
#   # then: repo as a git bundle, `cd repo && bash ~/sync.sh && source ~/env.sh`
# Never copy .env here: the tests need only ENCRYPTION_KEY=x (set in env.sh).
shutdown -h +600   # the safety net: the host stops after 10 h whatever runs
export DEBIAN_FRONTEND=noninteractive
apt-get update -q && apt-get install -yq docker.io git build-essential curl unixodbc jq
curl -sSL https://packages.microsoft.com/config/ubuntu/24.04/packages-microsoft-prod.deb -o /tmp/ms.deb \
  && dpkg -i /tmp/ms.deb && apt-get update -q && ACCEPT_EULA=Y apt-get install -yq msodbcsql18
usermod -aG docker ubuntu
PW="Aai-$(tr -d - < /proc/sys/kernel/random/uuid)x"   # per host, never a literal (as CI's)
docker run -d --name pg -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=analystai_eval -p 5432:5432 postgres:16
docker run -d --name mysql -e MYSQL_ROOT_PASSWORD=mysql -e MYSQL_DATABASE=analystai_eval -p 3306:3306 mysql:8.4
docker run -d --name mariadb -e MARIADB_ROOT_PASSWORD=mariadb -p 3307:3306 mariadb:11.4
docker run -d --name mssql -e ACCEPT_EULA=Y -e MSSQL_SA_PASSWORD="$PW" -p 1433:1433 mcr.microsoft.com/mssql/server:2022-CU27-GDR2-ubuntu-22.04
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
source ~/env.sh
uv sync --frozen --extra dev
EOF
chown ubuntu /home/ubuntu/env.sh /home/ubuntu/sync.sh
sudo -u ubuntu bash -c 'curl -LsSf https://astral.sh/uv/install.sh | sh'
touch /home/ubuntu/READY
