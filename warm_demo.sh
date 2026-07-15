#!/usr/bin/env bash
set -euo pipefail

BASE_URL="http://127.0.0.1:8000"
TENANT_ID="1001"
MODE="quick"
TIMEFRAMES_CSV=""
HORIZONS_CSV=""
CATEGORIES_CSV=""
MAX_CATEGORIES=0
TOP_N=8
KEEP_WARM=0
INTERVAL_SECONDS=30
WARM_CHAT=1
CURL_MAX_TIME=120
VERBOSE=0

usage() {
  cat <<'EOF'
Warm Commerce Insights Copilot cache before a walkthrough.

Usage:
  ./warm_demo.sh [options]

Options:
  --base-url URL            API base URL (default: http://127.0.0.1:8000)
  --tenant-id ID            Tenant id to warm (default: 1001)
  --mode quick|full         quick: default demo path, full: all categories/timeframes/horizons
  --timeframes CSV          Override timeframes (example: month,year)
  --horizons CSV            Override horizons in days (example: 7,30,90)
  --categories CSV          Override categories (example: ALL,Electronics,Beauty)
  --max-categories N        Limit non-ALL categories in full mode (default: 0 = no limit)
  --top-n N                 top_n query value for top-products/forecast (default: 8)
  --keep-warm               Run warm cycles continuously
  --interval-seconds N      Keep-warm cycle interval seconds (default: 30)
  --no-chat                 Skip copilot warmup call
  --curl-max-time N         Max seconds per request (default: 120)
  --verbose                 Print each request path as it runs
  -h, --help                Show this help

Examples:
  ./warm_demo.sh --mode quick
  ./warm_demo.sh --mode full --max-categories 4 --keep-warm --interval-seconds 25
  ./warm_demo.sh --categories ALL,Electronics --timeframes month --horizons 30
EOF
}

log() {
  printf '[%s] %s\n' "$(date '+%H:%M:%S')" "$*"
}

require_cmd() {
  command -v "$1" >/dev/null 2>&1 || {
    echo "Missing required command: $1" >&2
    exit 1
  }
}

csv_to_lines() {
  local csv="$1"
  python3 - "$csv" <<'PY'
import sys
for part in sys.argv[1].split(","):
    value = part.strip()
    if value:
        print(value)
PY
}

first_line() {
  printf '%s\n' "$1" | sed -n '1p'
}

dedupe_lines() {
  python3 <<'PY'
import sys
seen = set()
for line in sys.stdin:
    v = line.strip()
    if not v:
        continue
    key = v.lower()
    if key in seen:
        continue
    seen.add(key)
    print(v)
PY
}

limit_categories() {
  local max_categories="$1"
  python3 - "$max_categories" <<'PY'
import sys
max_categories = int(sys.argv[1])
lines = [ln.strip() for ln in sys.stdin if ln.strip()]
if max_categories <= 0:
    for ln in lines:
        print(ln)
    raise SystemExit(0)

all_present = any(ln.upper() == "ALL" for ln in lines)
others = [ln for ln in lines if ln.upper() != "ALL"]
trimmed = others[:max_categories]
if all_present:
    print("ALL")
for ln in trimmed:
    print(ln)
PY
}

fetch_categories() {
  curl -fsS --max-time "$CURL_MAX_TIME" --get "${BASE_URL}/api/categories" \
    --data-urlencode "tenant_id=${TENANT_ID}" | python3 <<'PY'
import json, sys
data = json.load(sys.stdin)
for value in data.get("categories", []):
    text = str(value).strip()
    if text:
        print(text)
PY
}

check_server() {
  curl -fsS --max-time 5 "${BASE_URL}/api/health" >/dev/null
}

build_json_payload() {
  local kind="$1"
  local category="$2"
  local timeframe="$3"
  local horizon="$4"
  python3 - "$kind" "$TENANT_ID" "$category" "$timeframe" "$horizon" <<'PY'
import json, sys
kind = sys.argv[1]
tenant_id = int(sys.argv[2])
category = sys.argv[3]
timeframe = sys.argv[4]
horizon = int(sys.argv[5])
if kind == "explain":
    payload = {
        "tenant_id": tenant_id,
        "category_id": category,
        "timeframe": timeframe,
        "horizon_days": horizon,
    }
elif kind == "chat":
    payload = {
        "tenant_id": tenant_id,
        "category_id": category,
        "timeframe": timeframe,
        "horizon_days": horizon,
        "question": "Give me a quick sales summary for this scope.",
    }
else:
    raise ValueError("Unsupported payload kind")
print(json.dumps(payload))
PY
}

verbose_request() {
  if [ "$VERBOSE" -eq 1 ]; then
    log "$*"
  fi
}

warm_once() {
  local calls=0
  local started_at
  started_at="$(date +%s)"

  while IFS= read -r timeframe; do
    [ -z "$timeframe" ] && continue
    while IFS= read -r category; do
      [ -z "$category" ] && continue

      verbose_request "GET /api/top-products tenant=${TENANT_ID} timeframe=${timeframe} category=${category}"
      curl -fsS --max-time "$CURL_MAX_TIME" --get "${BASE_URL}/api/top-products" \
        --data-urlencode "tenant_id=${TENANT_ID}" \
        --data-urlencode "timeframe=${timeframe}" \
        --data-urlencode "category_id=${category}" \
        --data-urlencode "top_n=${TOP_N}" >/dev/null
      calls=$((calls + 1))

      while IFS= read -r horizon; do
        [ -z "$horizon" ] && continue

        verbose_request "GET /api/forecast tenant=${TENANT_ID} category=${category} horizon=${horizon}"
        curl -fsS --max-time "$CURL_MAX_TIME" --get "${BASE_URL}/api/forecast" \
          --data-urlencode "tenant_id=${TENANT_ID}" \
          --data-urlencode "category_id=${category}" \
          --data-urlencode "horizon_days=${horizon}" \
          --data-urlencode "top_n=${TOP_N}" >/dev/null
        calls=$((calls + 1))

        verbose_request "POST /api/explainability tenant=${TENANT_ID} timeframe=${timeframe} category=${category} horizon=${horizon}"
        curl -fsS --max-time "$CURL_MAX_TIME" -X POST "${BASE_URL}/api/explainability" \
          -H 'Content-Type: application/json' \
          -d "$(build_json_payload explain "$category" "$timeframe" "$horizon")" >/dev/null
        calls=$((calls + 1))
      done <<< "$HORIZONS"
    done <<< "$CATEGORIES"
  done <<< "$TIMEFRAMES"

  if [ "$WARM_CHAT" -eq 1 ]; then
    local tf
    local hz
    local cat
    tf="$(first_line "$TIMEFRAMES")"
    hz="$(first_line "$HORIZONS")"
    cat="$(first_line "$CATEGORIES")"
    verbose_request "POST /api/llm-chat tenant=${TENANT_ID} timeframe=${tf} category=${cat} horizon=${hz}"
    curl -fsS --max-time "$CURL_MAX_TIME" -X POST "${BASE_URL}/api/llm-chat" \
      -H 'Content-Type: application/json' \
      -d "$(build_json_payload chat "$cat" "$tf" "$hz")" >/dev/null
    calls=$((calls + 1))
  fi

  local ended_at
  ended_at="$(date +%s)"
  log "Warm-up cycle complete: calls=${calls}, duration=$((ended_at - started_at))s"
}

while [ $# -gt 0 ]; do
  case "$1" in
    --base-url)
      BASE_URL="$2"
      shift 2
      ;;
    --tenant-id)
      TENANT_ID="$2"
      shift 2
      ;;
    --mode)
      MODE="$2"
      shift 2
      ;;
    --timeframes)
      TIMEFRAMES_CSV="$2"
      shift 2
      ;;
    --horizons)
      HORIZONS_CSV="$2"
      shift 2
      ;;
    --categories)
      CATEGORIES_CSV="$2"
      shift 2
      ;;
    --max-categories)
      MAX_CATEGORIES="$2"
      shift 2
      ;;
    --top-n)
      TOP_N="$2"
      shift 2
      ;;
    --keep-warm)
      KEEP_WARM=1
      shift
      ;;
    --interval-seconds)
      INTERVAL_SECONDS="$2"
      shift 2
      ;;
    --no-chat)
      WARM_CHAT=0
      shift
      ;;
    --curl-max-time)
      CURL_MAX_TIME="$2"
      shift 2
      ;;
    --verbose)
      VERBOSE=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown argument: $1" >&2
      usage
      exit 1
      ;;
  esac
done

if [ "$MODE" != "quick" ] && [ "$MODE" != "full" ]; then
  echo "--mode must be quick or full" >&2
  exit 1
fi

require_cmd curl
require_cmd python3

if [ -n "$TIMEFRAMES_CSV" ]; then
  TIMEFRAMES="$(csv_to_lines "$TIMEFRAMES_CSV")"
elif [ "$MODE" = "quick" ]; then
  TIMEFRAMES="month"
else
  TIMEFRAMES=$'week\nmonth\nyear'
fi

if [ -n "$HORIZONS_CSV" ]; then
  HORIZONS="$(csv_to_lines "$HORIZONS_CSV")"
elif [ "$MODE" = "quick" ]; then
  HORIZONS="30"
else
  HORIZONS=$'7\n30\n90'
fi

if [ -n "$CATEGORIES_CSV" ]; then
  CATEGORIES="$(csv_to_lines "$CATEGORIES_CSV" | dedupe_lines)"
elif [ "$MODE" = "quick" ]; then
  CATEGORIES="ALL"
else
  FETCHED_CATEGORIES="$(fetch_categories || true)"
  CATEGORIES="ALL"
  if [ -n "${FETCHED_CATEGORIES:-}" ]; then
    CATEGORIES="$(printf '%s\n%s\n' "$CATEGORIES" "$FETCHED_CATEGORIES" | dedupe_lines)"
  fi
  CATEGORIES="$(printf '%s\n' "$CATEGORIES" | limit_categories "$MAX_CATEGORIES")"
fi

if [ -z "$TIMEFRAMES" ] || [ -z "$HORIZONS" ] || [ -z "$CATEGORIES" ]; then
  echo "No warm-up targets resolved. Check your arguments." >&2
  exit 1
fi

check_server

log "Starting warm-up against ${BASE_URL} for tenant ${TENANT_ID} (mode=${MODE})"
log "Timeframes: $(printf '%s' "$TIMEFRAMES" | tr '\n' ',' | sed 's/,$//')"
log "Horizons: $(printf '%s' "$HORIZONS" | tr '\n' ',' | sed 's/,$//')"
log "Categories: $(printf '%s' "$CATEGORIES" | tr '\n' ',' | sed 's/,$//')"
log "Keep warm: $([ "$KEEP_WARM" -eq 1 ] && echo yes || echo no)"

if [ "$KEEP_WARM" -eq 1 ]; then
  cycle=1
  while true; do
    log "Cycle ${cycle} starting"
    warm_once
    cycle=$((cycle + 1))
    log "Sleeping ${INTERVAL_SECONDS}s before next cycle"
    sleep "$INTERVAL_SECONDS"
  done
else
  warm_once
fi
