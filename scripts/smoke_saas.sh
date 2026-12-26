#!/usr/bin/env bash
# Smoke: signup → BYOK → mint LWS key → call gateway → Calls row.
# Set OPENAI_API_KEY for a live provider call, or LWS_SMOKE_MOCK=1 with GW_OPENAI_URL
# pointing at a mock that returns OpenAI-shaped JSON (CI).
set -euo pipefail

ADMIN_BASE="${ADMIN_BASE:-http://127.0.0.1:8090}"
API_BASE="${API_BASE:-http://127.0.0.1:8080}"
EMAIL="${SMOKE_EMAIL:-smoke-$(date +%s)@example.com}"
PASSWORD="${SMOKE_PASSWORD:-smoke-password-please}"
PROVIDER_KEY="${OPENAI_API_KEY:-sk-smoke-mock-provider-key-xxxxxxxx}"
COOKIE_JAR="$(mktemp)"
trap 'rm -f "$COOKIE_JAR"' EXIT

cookie() {
  awk -F '\t' -v name="$1" '$6 == name { print $7; exit }' "$COOKIE_JAR"
}

echo "==> Sign up $EMAIL"
curl -fsS -c "$COOKIE_JAR" -b "$COOKIE_JAR" "$ADMIN_BASE/signup" -o /dev/null
CSRF="$(cookie lws_csrf)"
curl -fsS -c "$COOKIE_JAR" -b "$COOKIE_JAR" -X POST "$ADMIN_BASE/signup" \
  -H 'Content-Type: application/x-www-form-urlencoded' \
  --data-urlencode "email=$EMAIL" \
  --data-urlencode "password=$PASSWORD" \
  --data-urlencode "csrf_token=${CSRF}" \
  -o /dev/null -w 'signup %{http_code}\n'

curl -fsS -c "$COOKIE_JAR" -b "$COOKIE_JAR" "$ADMIN_BASE/login" -o /tmp/lws-login.html
CSRF="$(cookie lws_csrf)"
curl -fsS -c "$COOKIE_JAR" -b "$COOKIE_JAR" -X POST "$ADMIN_BASE/login" \
  -H 'Content-Type: application/x-www-form-urlencoded' \
  --data-urlencode "email=$EMAIL" \
  --data-urlencode "password=$PASSWORD" \
  --data-urlencode "csrf_token=${CSRF}" \
  -o /dev/null -w 'login %{http_code}\n'

echo "==> Connect (BYOK + mint)"
curl -fsS -c "$COOKIE_JAR" -b "$COOKIE_JAR" "$ADMIN_BASE/onboarding" -o /dev/null
CSRF="$(cookie lws_csrf)"
curl -fsS -c "$COOKIE_JAR" -b "$COOKIE_JAR" -X POST "$ADMIN_BASE/onboarding/connect" \
  -H 'Content-Type: application/x-www-form-urlencoded' \
  --data-urlencode "provider=openai" \
  --data-urlencode "api_key=$PROVIDER_KEY" \
  --data-urlencode "account=default" \
  --data-urlencode "label=smoke" \
  --data-urlencode "csrf_token=${CSRF}" \
  -o /dev/null -w 'connect %{http_code}\n'

LWS_KEY="$(cookie lws_flash)"
if [[ -z "$LWS_KEY" ]]; then
  echo "missing lws_flash cookie with minted key" >&2
  exit 1
fi

echo "==> Call gateway"
curl -fsS "$API_BASE/v1/chat/completions" \
  -H "Authorization: Bearer $LWS_KEY" \
  -H 'Content-Type: application/json' \
  -H 'X-Gw-Feature: smoke' \
  -d '{"model":"gpt-5.4-mini","messages":[{"role":"user","content":"Say hello in three words"}]}' \
  | head -c 400
echo

echo "==> Poll Calls API"
for _ in $(seq 1 40); do
  payload="$(curl -fsS -c "$COOKIE_JAR" -b "$COOKIE_JAR" \
    "$ADMIN_BASE/api/console?view=requests&days=1")"
  if python3 -c 'import json,sys; d=json.load(sys.stdin); raise SystemExit(0 if d.get("status")=="ok" and d.get("requests") else 1)' <<<"$payload"; then
    echo "Calls view has at least one request"
    exit 0
  fi
  sleep 1
done
echo "Timed out waiting for Calls row" >&2
exit 1
