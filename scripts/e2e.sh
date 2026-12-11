#!/usr/bin/env bash
# End-to-end check against the real Docker Compose stack.
#   ./scripts/e2e.sh            # builds, starts, tests, leaves the stack running
#   KEEP=0 ./scripts/e2e.sh     # tears the stack down afterwards
set -euo pipefail
cd "$(dirname "$0")/.."

BASE=${BASE:-http://localhost:${GATEWAY_PORT:-8000}}
export ADMIN_API_KEY=${ADMIN_API_KEY:-e2e-admin-key-$(date +%s)}
export MOCK_LATENCY_MS=${MOCK_LATENCY_MS:-600}
PASS=0; FAIL=0

ok()   { echo "  ✓ $1"; PASS=$((PASS+1)); }
bad()  { echo "  ✗ $1"; FAIL=$((FAIL+1)); }
check(){ if [ "$2" = "$3" ]; then ok "$1"; else bad "$1 (expected '$3', got '$2')"; fi; }
json() { python3 -c "import sys,json; d=json.load(sys.stdin); print($1)"; }

echo "▶ starting stack"
docker compose up -d --build --wait >/dev/null
trap '[ "${KEEP:-1}" = "0" ] && docker compose down -v >/dev/null' EXIT

for _ in $(seq 1 30); do curl -fs "$BASE/readyz" >/dev/null && break; sleep 1; done
check "gateway is ready" "$(curl -s "$BASE/readyz" | json 'd["status"]')" "ready"

echo "▶ tenants"
T=$(curl -s -X POST "$BASE/admin/tenants" -H "X-Admin-Key: $ADMIN_API_KEY" -H 'content-type: application/json' \
      -d '{"name":"e2e-co","rpm":8}')
KEY=$(echo "$T" | json 'd["api_key"]'); TID=$(echo "$T" | json 'd["tenant"]["id"]')
[[ "$KEY" == cg_* ]] && ok "created tenant $TID with key ${KEY:0:10}…" || bad "tenant creation: $T"
check "admin API rejects a wrong key" "$(curl -s -o /dev/null -w '%{http_code}' "$BASE/admin/tenants" -H 'X-Admin-Key: nope-nope')" "401"
check "chat rejects a missing key" "$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/v1/chat/completions" -d '{}')" "401"

ask() {  # ask <prompt> [extra curl args...] -> prints "x-cache latency_ms"
  local p=$1; shift
  curl -s -o /tmp/e2e_body.json -D /tmp/e2e_head.txt -w '%{time_total}' -X POST "$BASE/v1/chat/completions" \
    -H "Authorization: Bearer $KEY" -H 'content-type: application/json' "$@" \
    -d "{\"model\":\"mock-large\",\"messages\":[{\"role\":\"user\",\"content\":\"$p\"}]}" > /tmp/e2e_time.txt
  echo "$(grep -i '^x-cache:' /tmp/e2e_head.txt | tr -d '\r' | awk '{print $2}') $(python3 -c "print(int(float(open('/tmp/e2e_time.txt').read())*1000))")"
}

echo "▶ semantic cache"
read -r C1 MS1 <<<"$(ask 'What is the capital of France?')"; check "first call goes upstream" "$C1" "MISS"
read -r C2 MS2 <<<"$(ask 'What is the capital of France?')"; check "identical call is an exact hit" "$C2" "HIT-EXACT"
read -r C3 MS3 <<<"$(ask "What's the capital city of France?")"; check "reworded call is a semantic hit" "$C3" "HIT-SEMANTIC"
echo "    latency: miss ${MS1}ms, exact ${MS2}ms, semantic ${MS3}ms"
[ "$MS3" -lt "$MS1" ] && ok "cache hit is faster than upstream" || bad "cache hit not faster"
read -r C4 _ <<<"$(ask 'What is the capital of Germany?')"; check "different question is a miss" "$C4" "MISS"
read -r C5 _ <<<"$(ask 'What is the capital of France?' -H 'X-Cache-Control: bypass')"; check "X-Cache-Control: bypass skips the cache" "$C5" "BYPASS"

echo "▶ streaming"
S=$(curl -sN -X POST "$BASE/v1/chat/completions" -H "Authorization: Bearer $KEY" -H 'content-type: application/json' \
      -d '{"model":"mock-small","stream":true,"messages":[{"role":"user","content":"stream please"}]}')
check "SSE stream ends with [DONE]" "$(echo "$S" | grep -c 'data: \[DONE\]')" "1"
check "SSE stream carries content deltas" "$( [ "$(echo "$S" | grep -c '"content"')" -gt 3 ] && echo yes)" "yes"

echo "▶ rate limiting (8 rpm)"
CODES=""
for i in 1 2 3 4; do CODES+="$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/v1/chat/completions" \
  -H "Authorization: Bearer $KEY" -H 'content-type: application/json' \
  -d "{\"model\":\"mock-small\",\"messages\":[{\"role\":\"user\",\"content\":\"rl $i\"}]}") "; done
check "9th-12th requests in a minute are rejected" "$CODES" "200 200 429 429 "

echo "▶ metering"
U=$(curl -s "$BASE/v1/usage?days=1" -H "Authorization: Bearer $KEY")
check "requests metered" "$(echo "$U" | json 'd["totals"]["requests"]')" "8"
check "exact hits metered" "$(echo "$U" | json 'd["totals"]["cache_hits_exact"]')" "1"
check "semantic hits metered" "$(echo "$U" | json 'd["totals"]["cache_hits_semantic"]')" "1"
check "rate-limited requests metered" "$(echo "$U" | json 'd["totals"]["rate_limited"]')" "2"
check "savings recorded" "$(echo "$U" | json 'd["totals"]["saved_usd"] > 0')" "True"
check "metrics endpoint exports counters" "$(curl -s "$BASE/metrics" | grep -c '^cachegate_requests_today')" "1"
check "dashboard is served" "$(curl -s -o /dev/null -w '%{http_code}' "$BASE/dashboard/")" "200"

echo "▶ persistence: restart Redis and the gateway, cache and keys survive (AOF)"
docker compose restart redis gateway >/dev/null
for _ in $(seq 1 30); do curl -fs "$BASE/readyz" >/dev/null && break; sleep 1; done
sleep 60 & SLEEP=$!; echo "    (waiting out the rate-limit window)"; wait $SLEEP
read -r C6 _ <<<"$(ask "what's the capital of france")"; check "semantic cache still hits after restart" "$C6" "HIT-SEMANTIC"

echo
echo "passed: $PASS  failed: $FAIL"
[ "$FAIL" = 0 ]
