#!/bin/sh

# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (scripts/smoke-test.sh)
#   Purpose   : Smoke test through NGINX: readiness, login, knowledge search, SSE chat, internal
#               endpoints blocked.
#   Data flow : DF-1, DF-2, DF-5, DF-9
#   Input     : running stack
#   Output    : pass/fail
#   Used by   : make smoke
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
# Smoke test through NGINX: health, admin login, knowledge search, streaming chat.
set -eu
BASE="${BASE_URL:-http://localhost:${NGINX_HTTP_PORT:-8080}}"
EMAIL="${BOOTSTRAP_ADMIN_EMAIL:-admin@pmij.local}"
PASSWORD="${BOOTSTRAP_ADMIN_PASSWORD:-dev-change-me-Admin123!}"

fail() { echo "SMOKE FAIL: $*" >&2; exit 1; }

echo "1/5 readiness"
curl -fsS "$BASE/health/ready" | grep -q '"database"' || fail "readiness"

echo "2/5 admin login"
TOKEN=$(curl -fsS -X POST "$BASE/api/v1/auth/login" -H 'Content-Type: application/json' \
  -d "{\"email\":\"$EMAIL\",\"password\":\"$PASSWORD\"}" | sed -n 's/.*"access_token":"\([^"]*\)".*/\1/p')
[ -n "$TOKEN" ] || fail "login"

echo "3/5 knowledge search"
curl -fsS -X POST "$BASE/api/v1/knowledge/search" -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"query":"E-1042"}' | grep -q 'KB-1042' || fail "knowledge search (are the samples indexed?)"

echo "4/5 streaming chat"
OUT=$(curl -fsSN -X POST "$BASE/api/v1/chat/stream" -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"message":"Which devices are offline?"}')
echo "$OUT" | grep -q '^event: tool_complete' || fail "no tool activity in stream"
echo "$OUT" | grep -q '^event: done' || fail "stream did not finish"

echo "5/5 internal endpoints are not exposed"
code=$(curl -s -o /dev/null -w '%{http_code}' "$BASE/internal/v1/cms-config")
[ "$code" = "404" ] || fail "/internal reachable through NGINX ($code)"

echo "SMOKE OK"
