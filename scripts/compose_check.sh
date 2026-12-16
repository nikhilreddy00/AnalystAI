#!/usr/bin/env bash
# The compose stack, built and started as `docker compose up` starts it, and asked to answer
# (P58-118: every compose test read the YAML and none ran it; on main the frontend never built
# and the api never started). CI's `compose` job runs this on every run; locally: colima up, then
# `bash scripts/compose_check.sh` (not in pre-push: it can't assume colima).
# A throwaway env (no .env is read), project `aai-check`, everything removed at the end.
set -euo pipefail
cd "$(dirname "$0")/.."
P=aai-check
env_file=$(mktemp)
dc() { docker compose -p "$P" --env-file "$env_file" "$@"; }
fail() { echo "compose_check: $*" >&2; dc ps -a >&2 || true; dc logs --tail 50 >&2 || true; exit 1; }
cleanup() { dc --profile memory down -v --remove-orphans >/dev/null 2>&1 || true; rm -f "$env_file"; }
trap cleanup EXIT

for port in 5432 8000 3000; do
  if (exec 3<>"/dev/tcp/127.0.0.1/$port") 2>/dev/null; then
    echo "compose_check: port $port is taken (a dev stack or scripts/test_dbs.sh?): free it first" >&2
    exit 2
  fi
done

cat >"$env_file" <<EOF
ENCRYPTION_KEY=$(python3 -c 'import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())')
SUPABASE_URL=https://example.supabase.co
SUPABASE_ANON_KEY=compose-check-anon-key
APP_ENV=production
EOF

dc build || dc build   # one retry: the builds fetch from package mirrors
dc up -d --wait --wait-timeout 180 || fail "the stack didn't come up healthy"
sleep 15   # a worker that dies after start (no healthcheck: it serves nothing) shows as a restart
while read -r name status restarts; do
  [ "$status" = running ] && [ "$restarts" = 0 ] || fail "$name: $status after $restarts restarts"
done < <(docker inspect -f '{{.Name}} {{.State.Status}} {{.RestartCount}}' $(dc ps -aq))

health=$(curl -sf http://127.0.0.1:8000/health) || fail "/health didn't answer"
case "$health" in *'"status":"ok"'*'"persistent":true'*) ;; *) fail "/health said $health" ;; esac
code=$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:3000/)
[ "$code" = 200 ] || fail "the web app answered $code"
echo "compose_check: postgres, api, worker, frontend up; /health $health; web app 200"

# institutional memory (opt-in): the api reads it once at its start. The control first: without
# Qdrant the api says so once, so a count of 0 after is a real "memory on"
off=$(dc logs api 2>&1 | grep -c "memory disabled" || true)
[ "$off" = 1 ] || fail "without memory the api said 'memory disabled' $off times, not 1"
dc --profile memory up -d --wait --wait-timeout 120 qdrant || fail "qdrant didn't come up healthy"
dc up -d --wait --wait-timeout 120 --force-recreate --no-deps api || fail "the api didn't restart"
on=$(dc logs api 2>&1 | grep -c "memory disabled" || true)
[ "$on" = 0 ] || fail "with qdrant up the api still said 'memory disabled'"
echo "compose_check: memory: 'memory disabled' $off time(s) without qdrant, $on with it (qdrant reached; ollama not run here)"
echo "compose_check: ok"
