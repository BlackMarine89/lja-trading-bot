#!/usr/bin/env bash
# Overnight quality monitor — WIB until STOP_HOUR (default 08:00 next calendar day).
set -Eeuo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_DIR"

INTERVAL_S="${OVERNIGHT_INTERVAL_S:-1200}"
STOP_HOUR="${OVERNIGHT_STOP_HOUR:-8}"
PYTHON="${PROJECT_DIR}/.venv/bin/python"
SCRIPT="${PROJECT_DIR}/scripts/overnight_quality_monitor.py"
PID_FILE="${PROJECT_DIR}/data/ops/overnight_monitor.pid"
LOG="${PROJECT_DIR}/data/ops/overnight_monitor.log"

mkdir -p "${PROJECT_DIR}/data/ops"
echo $$ >"$PID_FILE"

# Session window: closes since bot boot (~20:28 WIB Jun 10) unless overridden
export OVERNIGHT_BOOT_TS="${OVERNIGHT_BOOT_TS:-1781095713}"

log() { printf '[%s] %s\n' "$(date '+%Y-%m-%d %H:%M:%S %z')" "$*" | tee -a "$LOG"; }

should_stop() {
  local h
  h="$(TZ=Asia/Jakarta date +%H)"
  if [[ "$h" -ge "$STOP_HOUR" && "$h" -lt 12 ]]; then
    return 0
  fi
  return 1
}

log "overnight monitor start pid=$$ interval=${INTERVAL_S}s stop_hour=${STOP_HOUR} boot_ts=${OVERNIGHT_BOOT_TS}"

while true; do
  if should_stop; then
    log "stop: reached morning window (hour=${STOP_HOUR}+ WIB)"
    break
  fi
  if ! pgrep -f "${PROJECT_DIR}/main.py" >/dev/null 2>&1; then
    log "ALERT bot main.py not running"
  fi
  "$PYTHON" "$SCRIPT" >>"$LOG" 2>&1 || log "snapshot failed"
  sleep "$INTERVAL_S"
done

log "overnight monitor finished"
rm -f "$PID_FILE"
