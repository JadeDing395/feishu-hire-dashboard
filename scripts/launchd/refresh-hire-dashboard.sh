#!/bin/bash
set -euo pipefail

PROJECT="${HIRE_DASHBOARD_ROOT:-$(cd "$(dirname "$0")/../.." && pwd)}"
DATA_DIR="${HIRE_DATA_DIR:-$PROJECT/.automation_tmp}"
OUT_HTML="${HIRE_DASHBOARD_OUT:-$PROJECT/dist/hire-dashboard.html}"
LOG_DIR="$PROJECT/logs"
mkdir -p "$LOG_DIR"
LOG="$LOG_DIR/refresh-$(date +%Y%m%d).log"

exec >>"$LOG" 2>&1

echo "==== $(date '+%Y-%m-%d %H:%M:%S') start ===="

cd "$PROJECT"

echo "[1/3] refreshing data..."
HIRE_DASHBOARD_ROOT="$PROJECT" /usr/bin/python3 "$PROJECT/scripts/refresh_hire_dashboard_data.py"

echo "[2/3] building dashboard..."
HIRE_DATA_DIR="$DATA_DIR" HIRE_DASHBOARD_OUT="$OUT_HTML" /usr/bin/python3 "$PROJECT/dashboard_build/build.py"

echo "[3/3] staging deploy dir..."
mkdir -p /tmp/hire-dashboard-deploy
cp "$OUT_HTML" /tmp/hire-dashboard-deploy/index.html

RECORDS=$(wc -l < "$DATA_DIR/hire_full_year.jsonl" | tr -d ' ')
SIZE=$(stat -f%z /tmp/hire-dashboard-deploy/index.html)
echo "==== done · records=$RECORDS · html=${SIZE}B ===="

if command -v osascript >/dev/null 2>&1; then
  /usr/bin/osascript -e "display notification \"Data refreshed · $RECORDS records\" with title \"Hire Dashboard\""
fi
