#!/usr/bin/env bash
# Install trading bot + supervisor as macOS LaunchAgents (run from Terminal.app, NOT Cursor).
set -Eeuo pipefail
IFS=$'\n\t'

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LAUNCH_AGENTS="${HOME}/Library/LaunchAgents"
UID_NUM="$(id -u)"
DOMAIN="gui/${UID_NUM}"

# shellcheck source=scripts/lib/runtime_host_guard.sh
source "${PROJECT_DIR}/scripts/lib/runtime_host_guard.sh"
runtime_host_refuse_cursor_start

# shellcheck source=scripts/lib/launchagent_ctl.sh
source "${PROJECT_DIR}/scripts/lib/launchagent_ctl.sh"

timestamp() {
  date "+%Y-%m-%d %H:%M:%S %z"
}

log() {
  printf '[%s] %s\n' "$(timestamp)" "$*"
}

install_plist() {
  local label="$1"
  local src="$2"
  local dst="${LAUNCH_AGENTS}/${label}.plist"
  mkdir -p "${LAUNCH_AGENTS}"
  cp "${src}" "${dst}"
  log "installed ${dst}"
  if launchagent_load "${label}" "${dst}"; then
    log "loaded ${label}"
  else
    log "ERROR: bootstrap failed for ${label} — run: bash scripts/repair_trading_bot_service.sh"
    return 1
  fi
}

log "install trading bot services (outside Cursor)"
launchagent_cleanup_stale_bot_lock "${PROJECT_DIR}"
install_plist "com.jarvis.tradingbot.binance" "${PROJECT_DIR}/deploy/com.jarvis.tradingbot.plist"
install_plist "com.jarvis.botsupervisor.binance" "${PROJECT_DIR}/deploy/com.jarvis.botsupervisor.plist"

sleep 5
log "status:"
launchctl print "${DOMAIN}/com.jarvis.tradingbot.binance" 2>&1 | /usr/bin/grep -E 'state =|program =' || true
launchctl print "${DOMAIN}/com.jarvis.botsupervisor.binance" 2>&1 | /usr/bin/grep -E 'state =|program =' || true
PIDS="$(pgrep -f "python.*${PROJECT_DIR}/main.py" || true)"
if [[ -n "${PIDS}" ]]; then
  log "bot running pid=${PIDS//$'\n'/,}"
else
  log "bot not running yet — supervisor will kickstart within 60s"
fi
log "health: bash scripts/check_bot_health.sh"
