#!/usr/bin/env bash
set -Eeuo pipefail
IFS=$'\n\t'

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LABEL="com.jarvis.htmldashboard.binance"
PLIST_TARGET="${HOME}/Library/LaunchAgents/${LABEL}.plist"
SERVER="${PROJECT_DIR}/dashboard/server.py"
PID_FILE="${PROJECT_DIR}/data/ops/html_dashboard.pid"
LOCK_DIR="${PROJECT_DIR}/.run/html_dashboard.lock"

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

stop_pid() {
  local pid="$1"
  if [[ -z "${pid}" ]]; then
    return 0
  fi
  if kill -0 "${pid}" 2>/dev/null; then
    kill "${pid}" 2>/dev/null || true
    sleep 2
    kill -0 "${pid}" 2>/dev/null && kill -9 "${pid}" 2>/dev/null || true
  fi
}

if [[ -f "${PID_FILE}" ]]; then
  stop_pid "$(<"${PID_FILE}")"
  rm -f "${PID_FILE}"
fi

matches="$(pgrep -f "dashboard/server.py" || true)"
if [[ -n "${matches}" ]]; then
  while IFS= read -r pid; do
    [[ -n "${pid}" ]] && stop_pid "${pid}"
  done <<<"${matches}"
fi

rm -rf "${LOCK_DIR}" 2>/dev/null || true
log "stopped ${LABEL}. Use scripts/install_html_dashboard_service.sh to re-enable auto-start."
