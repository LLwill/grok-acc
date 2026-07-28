#!/usr/bin/env bash
# Launch stable reauth parent.
# Default: direct nohup+caffeinate entry (works under launchd / normal shells).
# Optional: REAUTH_USE_TERMINAL=1 opens Terminal.app (needed under some agent shells).
#
# Usage:
#   ./scripts/reauth_failed_runner.sh
#   ./scripts/reauth_failed_runner.sh --emails-file logs/reauth_billing_targets.txt --limit 3
# Stop:
#   touch logs/reauth_failed.stop
#   kill "$(cat logs/reauth_failed.pid)"

set -u
cd "$(dirname "$0")/.."
ROOT="$(pwd)"
LOG_DIR="$ROOT/logs"
mkdir -p "$LOG_DIR"
ENTRY="$ROOT/scripts/_reauth_failed_terminal_entry.sh"
PID_FILE="$LOG_DIR/reauth_failed.pid"

ts() { date "+%Y-%m-%d %H:%M:%S"; }
log() { echo "[$(ts)] $*" | tee -a "$LOG_DIR/reauth_runner.log"; }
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

if [[ -f "$PID_FILE" ]]; then
  old="$(cat "$PID_FILE" 2>/dev/null || true)"
  if [[ -n "${old:-}" ]] && kill -0 "$old" 2>/dev/null; then
    log "already running pid=$old"
    exit 0
  fi
  mv "$PID_FILE" "$PID_FILE.stale.$(date +%s)" 2>/dev/null || true
fi

ARGS=("$@")
if [[ ${#ARGS[@]} -eq 0 ]]; then
  target_source="${REAUTH_TARGET_SOURCE:-$(config_value reauth_target_source)}"
  if [[ -n "${target_source:-}" && "$target_source" != "local" && "$target_source" != "none" ]]; then
    ARGS=(--target-source "$target_source" --fallback-cache --no-resume)
  elif [[ -f "$LOG_DIR/reauth_billing_targets.txt" ]]; then
    ARGS=(--emails-file "$LOG_DIR/reauth_billing_targets.txt" --no-resume)
  else
    ARGS=(--no-resume)
  fi
fi

start_direct() {
  log "daemonize entry: $ENTRY ${ARGS[*]}"
  nohup /usr/bin/caffeinate -dims bash "$ENTRY" "${ARGS[@]}" >/dev/null 2>&1 &
  disown || true
}

start_terminal() {
  ARGS_FILE="$LOG_DIR/reauth_runner_args.txt"
  : > "$ARGS_FILE"
  for a in "${ARGS[@]}"; do
    printf "%s\n" "$a" >> "$ARGS_FILE"
  done
  log "opening Terminal.app for stable GUI reauth; args=${ARGS[*]}"
  ROOT="$ROOT" ARGS_FILE="$ARGS_FILE" python3 - <<'PY'
import os, shlex, subprocess
from pathlib import Path
root = Path(os.environ["ROOT"])
args_file = Path(os.environ["ARGS_FILE"])
entry = root / "scripts" / "_reauth_failed_terminal_entry.sh"
args = [ln for ln in args_file.read_text(encoding="utf-8").splitlines() if ln != ""]
cmd = "cd " + shlex.quote(str(root)) + " && /usr/bin/caffeinate -dims bash " + shlex.quote(str(entry))
if args:
    cmd += " " + " ".join(shlex.quote(a) for a in args)
cmd += "; echo EXIT_CODE:$?; date"
ascmd = cmd.replace("\\", "\\\\").replace("\"", "\\\"")
script = (
    "tell application \"Terminal\"\n"
    "  activate\n"
    f"  do script \"{ascmd}\"\n"
    "end tell"
)
r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
if r.returncode != 0:
    raise SystemExit(r.stderr.strip() or r.stdout.strip() or f"osascript rc={r.returncode}")
if r.stdout.strip():
    print(r.stdout.strip())
PY
}

if [[ "${REAUTH_USE_TERMINAL:-0}" == "1" ]]; then
  if ! start_terminal; then
    log "Terminal launch failed — falling back to direct daemonize"
    start_direct
  fi
else
  start_direct
fi

for _ in $(seq 1 80); do
  if [[ -f "$PID_FILE" ]]; then
    pid="$(cat "$PID_FILE" 2>/dev/null || true)"
    if [[ -n "${pid:-}" ]] && kill -0 "$pid" 2>/dev/null; then
      log "started pid=$pid"
      log "logpath=$(cat "$LOG_DIR/reauth_failed.logpath" 2>/dev/null || echo pending)"
      sleep 1
      lp="$(cat "$LOG_DIR/reauth_failed.logpath" 2>/dev/null || true)"
      if [[ -n "${lp:-}" && -f "$lp" ]]; then
        tail -n 15 "$lp" | sed "s/^/[run] /" | tee -a "$LOG_DIR/reauth_runner.log" >/dev/null || true
      fi
      exit 0
    fi
  fi
  sleep 0.25
done
log "failed to observe running pid"
exit 1
