#!/usr/bin/env bash
# Stable entry: run parent under caffeinate inside current user session.
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT" || exit 1
LOG_DIR="$ROOT/logs"
mkdir -p "$LOG_DIR"

PY="$ROOT/.venv/bin/python"
[[ -x "$PY" ]] || PY="$(command -v python3)"

SLEEP_SEC="${SLEEP_SEC:-25}"
JITTER_SEC="${JITTER_SEC:-8}"
TIMEOUT_SEC="${TIMEOUT_SEC:-300}"
PID_FILE="$LOG_DIR/reauth_failed.pid"

stamp="$(date '+%Y%m%d_%H%M%S')"
RUN_LOG="$LOG_DIR/reauth_failed_run_${stamp}.log"
echo "$RUN_LOG" > "$LOG_DIR/reauth_failed.logpath"

if [[ -f "$PID_FILE" ]]; then
  old="$(cat "$PID_FILE" 2>/dev/null || true)"
  if [[ -n "${old:-}" ]] && kill -0 "$old" 2>/dev/null; then
    echo "[$(date '+%F %T')] already running pid=$old" | tee -a "$LOG_DIR/reauth_runner.log"
    exit 0
  fi
fi

if [[ -f "$LOG_DIR/reauth_failed.stop" ]]; then
  mv "$LOG_DIR/reauth_failed.stop" "$LOG_DIR/reauth_failed.stop.bak.$(date +%s)" 2>/dev/null || true
fi

echo $$ > "$PID_FILE"
trap 'rm -f "$PID_FILE"; echo "[$(date "+%F %T")] entry exit" >> "$LOG_DIR/reauth_runner.log"' EXIT INT TERM

echo "[$(date '+%F %T')] entry start pid=$$ log=$RUN_LOG args=$*" | tee -a "$LOG_DIR/reauth_runner.log" | tee -a "$RUN_LOG"

# Parent process only schedules children; caffeinate keeps machine awake.
/usr/bin/caffeinate -dims "$PY" -u "$ROOT/scripts/reauth_failed_cpa.py" \
  --sleep "$SLEEP_SEC" \
  --jitter "$JITTER_SEC" \
  --timeout "$TIMEOUT_SEC" \
  "$@" >>"$RUN_LOG" 2>&1
rc=$?
echo "[$(date '+%F %T')] entry finished rc=$rc" | tee -a "$LOG_DIR/reauth_runner.log" | tee -a "$RUN_LOG"
exit "$rc"
