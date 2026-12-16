#!/usr/bin/env bash
# The compose stack, built and started as `docker compose up` starts it, and asked to answer
# (P58-118: every compose test read the YAML and none ran it; on main the frontend never built
# and the api never started). CI's `compose` job runs this on every run; locally: colima up, then
# `bash scripts/compose_check.sh` (not in pre-push: it can't assume colima).
# A throwaway env (no .env is read), project `aai-check`, everything removed at the end. The
# host ports are dropped (an override, compose >= 2.24): each service is asked from inside its
# container, so the check runs beside a developer's own Postgres or dev stack.
set -euo pipefail
cd "$(dirname "$0")/.."
# The build writes ~5 GB of images and layers. On a Mac, colima's disk file grows on the host's
# disk and shrinks only when trimmed: two runs filled the Mac and docker's store failed with I/O
# errors (1b-3b-2-4 retro). So the host is asked first, and the check's images leave with it.
MIN_FREE_GB=10
free_gb=$(( $(df -Pk "$HOME" | awk 'NR==2 {print $4}') / 1048576 ))
if [ "$free_gb" -lt "$MIN_FREE_GB" ]; then
  echo "compose_check: ${free_gb} GB free, the build needs ${MIN_FREE_GB} GB. On colima, after" \
       "removing images: colima ssh -- sudo fstrim -v /var/lib/docker" >&2
  exit 2
fi
P=aai-check
tmp=$(mktemp -d)
env_file=$tmp/env
cat >"$tmp/no-ports.yml" <<'EOF'
services:
  postgres: {ports: !reset []}
  api: {ports: !reset []}
  frontend: {ports: !reset []}
  qdrant: {ports: !reset []}
  ollama: {ports: !reset []}
EOF
dc() { docker compose -p "$P" --env-file "$env_file" -f docker-compose.yml -f "$tmp/no-ports.yml" "$@"; }
fail() { echo "compose_check: $*" >&2; dc ps -a >&2 || true; dc logs --tail 50 >&2 || true; exit 1; }
cleanup() {
  dc --profile memory down -v --rmi local --remove-orphans >/dev/null 2>&1 \
    || echo "compose_check: cleanup failed: remove project $P's containers and images by hand" >&2
  rm -rf "$tmp"
}
trap cleanup EXIT

cat >"$env_file" <<EOF
ENCRYPTION_KEY=$(python3 -c 'import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())')
SUPABASE_URL=https://example.supabase.co
SUPABASE_ANON_KEY=compose-check-anon-key
APP_ENV=production
EOF

dc build || dc build   # one retry: the builds fetch from package mirrors
dc up -d --wait --wait-timeout 180 || fail "the stack didn't come up healthy"
sleep "${COMPOSE_CHECK_SETTLE:-15}"   # a worker that dies after start (no healthcheck) restarts
ids=$(dc ps -aq) || fail "compose couldn't list the containers"
[ -n "$ids" ] || fail "no container is listed"   # an empty list would check nothing and pass
# shellcheck disable=SC2086
states=$(docker inspect -f '{{.Name}} {{.State.Status}} {{.RestartCount}}' $ids) \
  || fail "docker inspect failed"
while read -r name status restarts; do
  [ "$status" = running ] && [ "$restarts" = 0 ] || fail "$name: $status after $restarts restarts"
done <<<"$states"

health=$(dc exec -T api python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=5).read().decode())") \
  || fail "/health didn't answer"
case "$health" in *'"status":"ok"'*'"persistent":true'*) ;; *) fail "/health said $health" ;; esac
dc exec -T frontend wget -q -O /dev/null http://127.0.0.1:3000/ || fail "the web app didn't answer 200"
echo "compose_check: postgres, api, worker, frontend up; /health $health; web app 200"

# institutional memory (opt-in): the api reads it once at its start. The control first: without
# Qdrant the api says so once, so a count of 0 after is a real "memory on". The warning's own line:
# Python prints the source line that raised it after it, and that line holds the words too.
said="UserWarning: Qdrant/Ollama unavailable"
count() {   # a log that doesn't read is a failure, never a count of 0 ("memory on")
  local logs
  logs=$(dc logs api 2>&1) || fail "the api's logs didn't read"
  grep -c "$said" <<<"$logs" || true
}
off=$(count) || exit 1
[ "$off" = 1 ] || fail "without memory the api warned '$said' $off times, not 1"
dc --profile memory up -d --wait --wait-timeout 120 qdrant || fail "qdrant didn't come up healthy"
dc up -d --wait --wait-timeout 120 --force-recreate --no-deps api || fail "the api didn't restart"
on=$(count) || exit 1
[ "$on" = 0 ] || fail "with qdrant up the api still warned '$said'"
echo "compose_check: memory: '$said' $off time(s) without qdrant, $on with it (qdrant reached; ollama not run here)"
echo "compose_check: ok"
