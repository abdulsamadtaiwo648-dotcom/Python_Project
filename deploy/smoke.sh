#!/usr/bin/env bash
# Smoke test for a deployed SoloBiz base URL.
#   deploy/smoke.sh https://solobiz-xxxx-ew.a.run.app
#
# Optional environment variables:
#   SMOKE_SITE_SLUG   a published business website slug (default: ada-atelier)
#   SMOKE_MEDIA_PATH  a real /media/<token> path from a published site.
#                     If unset, the script checks that an unknown token returns 404,
#                     which still proves the route is served.
#
# Exits non-zero if any check fails. Prints the HTTP status of every request.

set -u

BASE="${1:-}"
if [ -z "$BASE" ]; then
  echo "usage: $0 <base-url>" >&2
  exit 2
fi
BASE="${BASE%/}"
SLUG="${SMOKE_SITE_SLUG:-ada-atelier}"

pass=0
fail=0

# check <label> <expected-status> <curl args...>
check() {
  local label="$1" want="$2"
  shift 2
  local got
  got=$(curl -sS -o /tmp/smoke-body -w '%{http_code}' --max-time 30 "$@" 2>/dev/null || echo "000")
  if [ "$got" = "$want" ]; then
    echo "PASS  $label  -> $got"
    pass=$((pass + 1))
  else
    echo "FAIL  $label  -> $got (wanted $want)"
    fail=$((fail + 1))
  fi
}

check "GET /healthz" 200 "$BASE/healthz"
if grep -q '"status"' /tmp/smoke-body 2>/dev/null; then
  echo "      healthz body: $(head -c 200 /tmp/smoke-body)"
fi

check "GET /" 200 "$BASE/"
check "GET /login" 200 "$BASE/login"
check "GET /site/$SLUG" 200 "$BASE/site/$SLUG"

if [ -n "${SMOKE_MEDIA_PATH:-}" ]; then
  check "GET $SMOKE_MEDIA_PATH" 200 "$BASE$SMOKE_MEDIA_PATH"
else
  check "GET /media/<unknown token> (route served, 404)" 404 "$BASE/media/smoke-no-such-token"
fi

check "GET /api/session (anonymous)" 200 "$BASE/api/session"

# A state-changing request with no CSRF token must be refused. The app answers 400 with
# "Invalid request token", so both the status and the message are checked.
csrf_status=$(curl -sS -o /tmp/smoke-body -w '%{http_code}' --max-time 30 -X POST "$BASE/api/logout" 2>/dev/null || echo "000")
if [ "$csrf_status" = "400" ] && grep -q "Invalid request token" /tmp/smoke-body 2>/dev/null; then
  echo "PASS  POST /api/logout without CSRF is rejected  -> 400 (Invalid request token)"
  pass=$((pass + 1))
else
  echo "FAIL  POST /api/logout without CSRF is rejected  -> $csrf_status (wanted 400 with Invalid request token)"
  fail=$((fail + 1))
fi

echo
echo "passed: $pass  failed: $fail"
if [ "$fail" -ne 0 ]; then
  exit 1
fi
