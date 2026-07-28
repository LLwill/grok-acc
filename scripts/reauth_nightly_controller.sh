#!/usr/bin/env bash
# Nightly reauth window controller for CPA failed Grok accounts.
#
# Intended schedule: run every 10-15 minutes via launchd.
# Active window: local 00:00 <= now < 06:00
#
# Behavior:
#   - Inside window: ensure reauth daemon is running (start once if idle)
#   - Outside window: request stop if running
#   - First start of each local night rotates progress so the failed set is fresh
#
# Manual:
#   ./scripts/reauth_nightly_controller.sh            # auto by clock
#   ./scripts/reauth_nightly_controller.sh --status
#   ./scripts/reauth_nightly_controller.sh --start-now # ignore window, start
#   ./scripts/reauth_nightly_controller.sh --stop-now  # request stop
#
# Env:
#   WINDOW_START_HOUR=0 WINDOW_END_HOUR=6
#   SLEEP_SEC=25 JITTER_SEC=8 TIMEOUT_SEC=300

set -u
# NOTE: launchd under Documents often hits "Operation not permitted" (TCC).
# If com.grok-acc.reauth-nightly exits 126, grant Full Disk Access to /bin/bash
# or move this repo out of ~/Documents and update the LaunchAgent paths.
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT" || exit 1
LOG_DIR="$ROOT/logs"
mkdir -p "$LOG_DIR"

WINDOW_START_HOUR="${WINDOW_START_HOUR:-0}"
WINDOW_END_HOUR="${WINDOW_END_HOUR:-6}"
PID_FILE="$LOG_DIR/reauth_failed.pid"
STOP_FLAG="$LOG_DIR/reauth_failed.stop"
STATUS_FILE="$LOG_DIR/reauth_failed_status.json"
NIGHT_MARKER="$LOG_DIR/reauth_nightly_active_date"
CTRL_LOG="$LOG_DIR/reauth_nightly_controller.log"
RUNNER="$ROOT/scripts/reauth_failed_runner.sh"

ts() { date '+%Y-%m-%d %H:%M:%S'; }
log() { echo "[$(ts)] $*" | tee -a "$CTRL_LOG"; }
config_value() {
  python3 - "$1" <<'PY'
import json, sys
from pathlib import Path
key = sys.argv[1]
try:
    data = json.loads(Path("config.json").read_text(encoding="utf-8"))
except Exception:
    data = {}
value = data.get(key, "") if isinstance(data, dict) else ""
print(str(value or "").strip())
PY
}

hour_now() { date '+%H' | sed 's/^0//'; }
date_now() { date '+%Y-%m-%d'; }

in_window() {
  local h
  h="$(hour_now)"
  # half-open interval [start, end)
  if (( WINDOW_START_HOUR < WINDOW_END_HOUR )); then
    (( h >= WINDOW_START_HOUR && h < WINDOW_END_HOUR ))
  else
    # e.g. 22..6 overnight wrap
    (( h >= WINDOW_START_HOUR || h < WINDOW_END_HOUR ))
  fi
}

is_running() {
  local pid
  [[ -f "$PID_FILE" ]] || return 1
  pid="$(cat "$PID_FILE" 2>/dev/null || true)"
  [[ -n "${pid:-}" ]] || return 1
  kill -0 "$pid" 2>/dev/null
}

request_stop() {
  mkdir -p "$LOG_DIR"
  date > "$STOP_FLAG"
  log "stop requested (window closed or --stop-now)"
}

prepare_fresh_night_progress() {
  local today marker
  today="$(date_now)"
  marker=""
  [[ -f "$NIGHT_MARKER" ]] && marker="$(cat "$NIGHT_MARKER" 2>/dev/null || true)"
  if [[ "$marker" == "$today" ]]; then
    return 0
  fi
  if [[ -f "$LOG_DIR/reauth_failed_progress.json" ]]; then
    cp "$LOG_DIR/reauth_failed_progress.json" \
      "$LOG_DIR/reauth_failed_progress.nightly.bak.${today}.json" 2>/dev/null || true
    # empty progress for a fresh failed-set pass this night
    printf '%s\n' '{"success":{},"failed":{},"skipped":{},"updated_at":"'"$(date -u +%Y-%m-%dT%H:%M:%S)"'","note":"nightly rotated"}' \
      > "$LOG_DIR/reauth_failed_progress.json"
  fi
  if [[ -f "$STOP_FLAG" ]]; then
    mv "$STOP_FLAG" "$LOG_DIR/reauth_failed.stop.bak.$(date +%s)" 2>/dev/null || true
  fi
  echo "$today" > "$NIGHT_MARKER"
  log "night progress rotated for $today"
}

start_reauth() {
  prepare_fresh_night_progress
  if is_running; then
    log "already running pid=$(cat "$PID_FILE")"
    return 0
  fi
  EMAILS_FILE="${EMAILS_FILE:-$LOG_DIR/reauth_billing_targets.txt}"
  target_source="${REAUTH_TARGET_SOURCE:-$(config_value reauth_target_source)}"
  extra=(--no-resume)
  if [[ -n "${target_source:-}" && "$target_source" != "local" && "$target_source" != "none" ]]; then
    extra+=(--target-source "$target_source" --fallback-cache)
    log "starting reauth_failed_runner --no-resume --target-source $target_source (window ${WINDOW_START_HOUR}:00-${WINDOW_END_HOUR}:00)"
  elif [[ -f "$EMAILS_FILE" ]]; then
    extra+=(--emails-file "$EMAILS_FILE")
    log "starting reauth_failed_runner --no-resume --emails-file $EMAILS_FILE (window ${WINDOW_START_HOUR}:00-${WINDOW_END_HOUR}:00)"
  else
    log "WARN: $EMAILS_FILE missing; falling back to CPA failed>0"
    log "starting reauth_failed_runner --no-resume (window ${WINDOW_START_HOUR}:00-${WINDOW_END_HOUR}:00)"
  fi
  # --no-resume: take current target set each night; progress only tracks tonight
  nohup "$RUNNER" "${extra[@]}" >/dev/null 2>&1 &
  disown || true
  sleep 8
  if is_running; then
    log "started pid=$(cat "$PID_FILE") logpath=$(cat "$LOG_DIR/reauth_failed.logpath" 2>/dev/null || echo pending)"
    return 0
  fi
  log "ERROR: failed to start reauth runner"
  return 1
}

print_status() {
  local running=false pid="" phase="" msg="" ok="" fail="" cur="" total="" idx=""
  if is_running; then
    running=true
    pid="$(cat "$PID_FILE" 2>/dev/null || true)"
  fi
  if [[ -f "$STATUS_FILE" ]]; then
    # lightweight parse without requiring jq
    phase="$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(d.get("phase",""))' "$STATUS_FILE" 2>/dev/null || true)"
    msg="$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(d.get("message",""))' "$STATUS_FILE" 2>/dev/null || true)"
    ok="$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(d.get("ok",""))' "$STATUS_FILE" 2>/dev/null || true)"
    fail="$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(d.get("fail",""))' "$STATUS_FILE" 2>/dev/null || true)"
    cur="$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(d.get("current_email",""))' "$STATUS_FILE" 2>/dev/null || true)"
    idx="$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(d.get("index",""))' "$STATUS_FILE" 2>/dev/null || true)"
    total="$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(d.get("total",""))' "$STATUS_FILE" 2>/dev/null || true)"
  fi
  cat <<STATUS
time=$(ts)
in_window=$(in_window && echo true || echo false)
window=${WINDOW_START_HOUR}:00-${WINDOW_END_HOUR}:00
running=$running
pid=${pid:-}
phase=${phase:-}
message=${msg:-}
progress=${idx:-}/${total:-}
ok=${ok:-}
fail=${fail:-}
current=${cur:-}
night_marker=$(cat "$NIGHT_MARKER" 2>/dev/null || echo none)
STATUS
}

cmd="${1:-auto}"
case "$cmd" in
  --status|status)
    print_status
    ;;
  --start-now|start-now)
    start_reauth
    print_status
    ;;
  --stop-now|stop-now)
    request_stop
    print_status
    ;;
  auto|"")
    if in_window; then
      start_reauth
    else
      if is_running; then
        request_stop
      else
        log "outside window ${WINDOW_START_HOUR}:00-${WINDOW_END_HOUR}:00; idle"
      fi
    fi
    ;;
  *)
    echo "usage: $0 [--status|--start-now|--stop-now|auto]" >&2
    exit 2
    ;;
esac
