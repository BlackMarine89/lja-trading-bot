#!/usr/bin/env bash
# Install HTML dashboard (zero-API) as macOS LaunchAgent.
set -Eeuo pipefail
IFS=$'\n\t'

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LAUNCH_AGENTS="${HOME}/Library/LaunchAgents"
LABEL="com.jarvis.htmldashboard.binance"
UID_NUM="$(id -u)"
DOMAIN="gui/${UID_NUM}"
PORT="${DASHBOARD_HTTP_PORT:-8600}"

# shellcheck source=scripts/lib/runtime_host_guard.sh
source "${PROJECT_DIR}/scripts/lib/runtime_host_guard.sh"
runtime_host_refuse_cursor_start

timestamp() {
  date "+%Y-%m-%d %H:%M:%S %z"
}

log() {
  printf '[%s] %s\n' "$(timestamp)" "$*"
}

mkdir -p "${LAUNCH_AGENTS}"
DST="${LAUNCH_AGENTS}/${LABEL}.plist"
cp "${PROJECT_DIR}/deploy/com.jarvis.htmldashboard.plist" "${DST}"
log "installed ${DST}"

launchctl bootout "${DOMAIN}/${LABEL}" >/dev/null 2>&1 || true
launchctl bootstrap "${DOMAIN}" "${DST}"
log "loaded ${LABEL} (RunAtLoad + KeepAlive — starts on login/reboot)"

sleep 4
if launchctl print "${DOMAIN}/${LABEL}" >/dev/null 2>&1; then
  launchctl print "${DOMAIN}/${LABEL}" 2>&1 | /usr/bin/grep -E 'state =|program =' || true
else
  log "WARNING: LaunchAgent not visible after bootstrap"
fi

PIDS="$(pgrep -f "dashboard/server.py" || true)"
if [[ -n "${PIDS}" ]]; then
  log "html dashboard running pid=${PIDS//$'\n'/,} url=http://127.0.0.1:${PORT}"
else
  log "html dashboard starting — check: bash scripts/check_html_dashboard_health.sh"
fi
