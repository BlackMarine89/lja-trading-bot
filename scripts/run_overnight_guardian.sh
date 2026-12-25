#!/usr/bin/env bash
# Quality guardian — monitor trade quality + auto-tune burst (24/7 crypto-aware).
set -uo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_DIR"

INTERVAL_S="${GUARDIAN_INTERVAL_S:-1200}"
# 0 = never auto-stop (crypto 24/7). Set 8 for stop at 08:00–12:00 WIB window.
STOP_HOUR="${GUARDIAN_STOP_HOUR:-0}"
PYTHON="${PROJECT_DIR}/.venv/bin/python"
SCRIPT="${PROJECT_DIR}/scripts/overnight_guardian.py"
QUALITY_SCRIPT="${PROJECT_DIR}/scripts/overnight_quality_monitor.py"
LOCK_FILE="${PROJECT_DIR}/.run/overnight_guardian.lock"
PID_FILE="${PROJECT_DIR}/data/ops/overnight_guardian.pid"
LOG="${PROJECT_DIR}/data/ops/overnight_guardian.log"

mkdir -p "${PROJECT_DIR}/data/ops" "${PROJECT_DIR}/.run"
touch "${LOG}"

if [[ -z "${OVERNIGHT_BOOT_TS:-}" ]]; then
  export OVERNIGHT_BOOT_TS="$("$PYTHON" - <<'PY'
import subprocess
import time
from pathlib import Path
root = Path(".").resolve()
boot = time.time() - 3600
pid_file = root / "data" / "ops" / "bot.pid"
if pid_file.is_file():
    try:
        pid = int(pid_file.read_text().strip())
        r = subprocess.run(
            ["ps", "-p", str(pid), "-o", "lstart="],
            capture_output=True,
            text=True,
            check=False,
        )
        if r.stdout.strip():
            from datetime import datetime
            dt = datetime.strptime(r.stdout.strip(), "%a %b %d %H:%M:%S %Y")
            boot = dt.timestamp()
    except Exception:
        pass
print(int(boot))
PY
)"
fi

log() {
  printf '[%s] %s\n' "$(date '+%Y-%m-%d %H:%M:%S %z')" "$*" >>"${LOG}"
}

should_stop() {
  if [[ "${STOP_HOUR}" -eq 0 ]]; then
    return 1
  fi
  local h
  h="$(TZ=Asia/Jakarta date +%H)"
  if [[ "$h" -ge "$STOP_HOUR" && "$h" -lt 12 ]]; then
    return 0
  fi
  return 1
}

acquire_lock() {
  if [[ -d "${LOCK_FILE}" ]]; then
    old="$(cat "${LOCK_FILE}/pid" 2>/dev/null || true)"
    if [[ -n "${old}" ]] && kill -0 "${old}" 2>/dev/null; then
      log "another guardian running pid=${old} — exiting duplicate"
      exit 0
    fi
    rm -rf "${LOCK_FILE}"
  fi
  if ! mkdir "${LOCK_FILE}" 2>/dev/null; then
    log "cannot acquire guardian lock"
    exit 1
  fi
  echo $$ >"${LOCK_FILE}/pid"
  echo $$ >"${PID_FILE}"
}

release_lock() {
  rm -rf "${LOCK_FILE}" 2>/dev/null || true
  rm -f "${PID_FILE}" 2>/dev/null || true
}

trap release_lock EXIT INT TERM

acquire_lock
log "guardian start pid=$$ interval=${INTERVAL_S}s stop_hour=${STOP_HOUR} boot_ts=${OVERNIGHT_BOOT_TS}"

while true; do
  if should_stop; then
    log "stop: morning window (${STOP_HOUR}:00 WIB)"
    break
  fi
  if ! pgrep -f "${PROJECT_DIR}/main.py" >/dev/null 2>&1; then
    log "ALERT bot main.py not running — kickstart com.jarvis.tradingbot.binance"
    launchctl kickstart -k "gui/$(id -u)/com.jarvis.tradingbot.binance" >>"${LOG}" 2>&1 || \
      log "kickstart failed — run bash scripts/install_trading_bot_service.sh from Terminal.app"
  fi
  if ! "$PYTHON" "$QUALITY_SCRIPT" >>"${LOG}" 2>&1; then
    log "quality snapshot failed"
  fi
  if ! "$PYTHON" "$SCRIPT" >>"${LOG}" 2>&1; then
    log "guardian tick failed"
  fi
  sleep "${INTERVAL_S}" || sleep 60
done

log "guardian finished"
