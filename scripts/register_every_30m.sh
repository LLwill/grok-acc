#!/usr/bin/env bash
# Run one Grok registration about every 30 minutes, with random jitter.
# Usage:
#   ./scripts/register_every_30m.sh
#   INTERVAL_SEC=1800 JITTER_SEC=300 MAX_RUNS=0 ./scripts/register_every_30m.sh
# Stop:
#   kill $(cat logs/register_every_30m.pid)

set -u
cd "$(dirname "$0")/.."
ROOT="$(pwd)"
LOG_DIR="$ROOT/logs"
mkdir -p "$LOG_DIR"

INTERVAL_SEC="${INTERVAL_SEC:-1800}"   # 30 minutes
JITTER_SEC="${JITTER_SEC:-300}"       # ± up to 5 minutes
MAX_RUNS="${MAX_RUNS:-0}"             # 0 = forever
EXTRA="${EXTRA:-1}"
THREADS="${THREADS:-1}"
MINT_WORKERS="${MINT_WORKERS:-1}"

PY="$ROOT/.venv/bin/python"
if [[ ! -x "$PY" ]]; then
  if command -v python3 >/dev/null 2>&1; then
    PY="$(command -v python3)"
  else
    echo "[fatal] no python found" | tee -a "$LOG_DIR/scheduler.log"
    exit 1
  fi
fi

ts() { date '+%Y-%m-%d %H:%M:%S'; }
log() { echo "[$(ts)] $*" | tee -a "$LOG_DIR/scheduler.log"; }

# Avoid double-start
PID_FILE="$LOG_DIR/register_every_30m.pid"
if [[ -f "$PID_FILE" ]]; then
  old="$(cat "$PID_FILE" 2>/dev/null || true)"
  if [[ -n "${old:-}" ]] && kill -0 "$old" 2>/dev/null; then
    log "already running pid=$old"
    exit 0
  fi
fi
echo $$ > "$PID_FILE"
trap 'rm -f "$PID_FILE"; log "scheduler stopped"; exit 0' INT TERM

log "scheduler start root=$ROOT interval=${INTERVAL_SEC}s jitter=±${JITTER_SEC}s max_runs=${MAX_RUNS:-forever} extra=$EXTRA threads=$THREADS mint_workers=$MINT_WORKERS py=$PY"

run_n=0
while true; do
  run_n=$((run_n + 1))
  stamp="$(date '+%Y%m%d-%H%M%S')"
  run_log="$LOG_DIR/register_${stamp}.log"
  log "=== run #$run_n start -> $run_log ==="

  # Optional: remind user to rotate Clash node manually / via their own automation.
  log "hint: if you want different exit IP, switch Clash node before this run"

  set +e
  "$PY" -u register_cli.py --extra "$EXTRA" --threads "$THREADS" --mint-workers "$MINT_WORKERS" \
    >>"$run_log" 2>&1
  rc=$?
  set -e
  log "=== run #$run_n done rc=$rc ==="
  tail -n 30 "$run_log" | sed 's/^/[runlog] /' | tee -a "$LOG_DIR/scheduler.log" >/dev/null || true

  if [[ "$MAX_RUNS" -gt 0 && "$run_n" -ge "$MAX_RUNS" ]]; then
    log "reached MAX_RUNS=$MAX_RUNS, exit"
    break
  fi

  # sleep = interval + random(-jitter, +jitter)
  if [[ "$JITTER_SEC" -gt 0 ]]; then
    # bash $RANDOM 0..32767
    j=$(( RANDOM % (JITTER_SEC * 2 + 1) - JITTER_SEC ))
  else
    j=0
  fi
  sleep_sec=$(( INTERVAL_SEC + j ))
  if [[ "$sleep_sec" -lt 60 ]]; then
    sleep_sec=60
  fi
  next_at="$(date -v+"${sleep_sec}S" '+%Y-%m-%d %H:%M:%S' 2>/dev/null || date -d "+${sleep_sec} seconds" '+%Y-%m-%d %H:%M:%S' 2>/dev/null || echo "+${sleep_sec}s")"
  log "sleep ${sleep_sec}s (interval ${INTERVAL_SEC} + jitter ${j}); next around ${next_at}"
  sleep "$sleep_sec"
done

rm -f "$PID_FILE"
log "scheduler exit"
