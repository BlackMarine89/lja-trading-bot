#!/usr/bin/env bash
set -Eeuo pipefail
IFS=$'\n\t'

LABEL="com.jarvis.tradingbot.binance"
PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PLIST_SRC="${PROJECT_DIR}/deploy/com.jarvis.tradingbot.plist"
PLIST_TARGET="${HOME}/Library/LaunchAgents/${LABEL}.plist"
LOCK_DIR="${PROJECT_DIR}/.run/tradingbot.lock"
PID_FILE="${LOCK_DIR}/pid"

timestamp() {
  date "+%Y-%m-%d %H:%M:%S %z"
}

log() {
  printf '[%s] %s\n' "$(timestamp)" "$*"
}

if launchctl print "gui/$(id -u)/${LABEL}" >/dev/null 2>&1; then
  log "bootout active LaunchAgent ${LABEL}"
  launchctl bootout "gui/$(id -u)" "${PLIST_TARGET}" >/dev/null 2>&1 || true
fi

if [[ -f "${PID_FILE}" ]]; then
  pid="$(<"${PID_FILE}")"
  if [[ -n "${pid}" ]] && kill -0 "${pid}" 2>/dev/null; then
    log "sending SIGTERM to pid=${pid}"
    kill -TERM "${pid}" || true
  fi
fi

pkill -f "python.*${PROJECT_DIR}/main.py" >/dev/null 2>&1 || true
rm -rf "${LOCK_DIR}" >/dev/null 2>&1 || true

RUNTIME_LOCK="${PROJECT_DIR}/data/runtime/runtime.lock"
if [[ -f "${RUNTIME_LOCK}" ]]; then
  runtime_pid="$(python3 - <<'PY' "${RUNTIME_LOCK}"
import json, sys
from pathlib import Path
try:
    print(int(json.loads(Path(sys.argv[1]).read_text()).get("pid") or 0))
except Exception:
    print(0)
PY
)"
  if [[ "${runtime_pid}" -le 0 ]] || ! kill -0 "${runtime_pid}" 2>/dev/null; then
    rm -f "${RUNTIME_LOCK}" >/dev/null 2>&1 || true
    log "removed stale runtime.lock pid=${runtime_pid}"
  fi
fi

log "stopped ${LABEL}. Use scripts/start_trading_bot.sh for manual run."
