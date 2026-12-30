#!/usr/bin/env bash
# Start LWS SaaS apps on the host against Neon + Upstash (official),
# or against local Compose Postgres and Redis.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

for env_file in .env .env.local .env.saas; do
  if [[ -f "$env_file" ]]; then
    set -a
    # shellcheck disable=SC1090
    source "$env_file"
    set +a
  fi
done

: "${LWS_CREDENTIALS_KEY:?Set LWS_CREDENTIALS_KEY (or copy .env.saas.example to .env.saas)}"
: "${LWS_SESSION_SECRET:?Set LWS_SESSION_SECRET}"
: "${DATABASE_URL:?Set DATABASE_URL to your Neon pooled connection string}"
: "${GW_REDIS_URL:?Set GW_REDIS_URL to your Redis connection string}"

admin_port="${LWS_ADMIN_PORT:-8090}"
export GW_LISTEN="${GW_LISTEN:-127.0.0.1:8080}"

export LWS_MODE="${LWS_MODE:-saas}"
export LWS_COOKIE_SECURE="${LWS_COOKIE_SECURE:-auto}"
export LWS_ALLOW_ANY_HOST="${LWS_ALLOW_ANY_HOST:-1}"
export LWS_PUBLIC_API_BASE="${LWS_PUBLIC_API_BASE:-http://$GW_LISTEN}"
export LWS_CONSOLE_BASE="${LWS_CONSOLE_BASE:-http://127.0.0.1:$admin_port}"
export LWS_MAIL_DRIVER="${LWS_MAIL_DRIVER:-console}"
export LWS_MIGRATE_DATABASE_URL="${DATABASE_URL_UNPOOLED:-${LWS_MIGRATE_DATABASE_URL:-$DATABASE_URL}}"
export LWS_DASHBOARD_DATABASE_URL="${LWS_DASHBOARD_DATABASE_URL:-$DATABASE_URL}"
export LWS_ISSUES_DATABASE_URL="${LWS_ISSUES_DATABASE_URL:-$DATABASE_URL}"
export PATH="${PATH}:/opt/homebrew/opt/go/bin"

local_postgres=0
local_redis=0
case "$DATABASE_URL" in
  *127.0.0.1*|*localhost*) local_postgres=1 ;;
esac
case "$GW_REDIS_URL" in
  *127.0.0.1*|*localhost*) local_redis=1 ;;
esac

if [[ "${LWS_USE_LOCAL_DATA:-}" == "1" || ( "$local_postgres" == "1" && "$local_redis" == "1" ) ]]; then
  echo "==> Local Postgres + Redis (Compose)"
  : "${LWS_DB_PASSWORD:?Set LWS_DB_PASSWORD for local Compose Postgres}"
  docker compose --project-directory . -f deploy/compose/compose.yaml up -d --wait
else
  echo "==> Using the configured Postgres and Redis endpoints"
fi

echo "==> Python deps"
uv sync --locked --extra admin

echo "==> Migrate (Neon direct URL when LWS_MIGRATE_DATABASE_URL is set)"
uv run --locked python -m lws.ledger --migrate

runtime_dir="${LWS_RUNTIME_DIR:-$ROOT/.local/saas-logs}"
umask 077
mkdir -p "$runtime_dir"
export LWS_WRITER_READY_FILE="$runtime_dir/writer.ready"
rm -f "$LWS_WRITER_READY_FILE"
if [[ ! -x .local/bin/lws-gateway ]]; then
  mkdir -p .local/bin
  go build -mod=readonly -o .local/bin/lws-gateway ./cmd/gateway
fi
echo "==> Writer"
uv run --locked --no-sync python -m lws.ledger >"$runtime_dir/writer.log" 2>&1 &
writer_pid=$!
echo "$writer_pid" >"$runtime_dir/writer.pid"

echo "==> Gateway"
.local/bin/lws-gateway >"$runtime_dir/gateway.log" 2>&1 &
gateway_pid=$!
echo "$gateway_pid" >"$runtime_dir/gateway.pid"

echo "==> Admin"
uv run --locked --no-sync python -m lws.console --host 127.0.0.1 --port "$admin_port" >"$runtime_dir/admin.log" 2>&1 &
admin_pid=$!
echo "$admin_pid" >"$runtime_dir/admin.pid"

for i in $(seq 1 60); do
  if ! kill -0 "$writer_pid" "$gateway_pid" "$admin_pid" 2>/dev/null; then
    break
  fi
  if [[ -f "$LWS_WRITER_READY_FILE" ]] &&
    curl -fsS "http://127.0.0.1:$admin_port/readyz" >/dev/null 2>&1 &&
    curl -fsS "http://$GW_LISTEN/readyz" >/dev/null 2>&1; then
    echo "SaaS stack ready:"
    echo "  console  $LWS_CONSOLE_BASE"
    echo "  gateway  $LWS_PUBLIC_API_BASE"
    echo "  logs     $runtime_dir/"
    printf 'Stop with: kill %s %s %s\n' "$writer_pid" "$gateway_pid" "$admin_pid"
    exit 0
  fi
  sleep 1
done
echo "LWS services did not become ready. See logs in $runtime_dir." >&2
kill "$writer_pid" "$gateway_pid" "$admin_pid" 2>/dev/null || true
exit 1
