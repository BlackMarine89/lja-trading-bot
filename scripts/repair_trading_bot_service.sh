#!/usr/bin/env bash
# Repair bot LaunchAgent + stale locks (safe from Terminal.app; refuses Cursor shell).
set -Eeuo pipefail
IFS=$'\n\t'

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LAUNCH_AGENTS="${HOME}/Library/LaunchAgents"
LABEL="com.jarvis.tradingbot.binance"
PLIST_SRC="${PROJECT_DIR}/deploy/com.jarvis.tradingbot.plist"
PLIST_DST="${LAUNCH_AGENTS}/${LABEL}.plist"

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

log "repair: cleaning stale locks"
launchagent_cleanup_stale_bot_lock "${PROJECT_DIR}"

log "repair: reloading ${LABEL}"
mkdir -p "${LAUNCH_AGENTS}"
cp "${PLIST_SRC}" "${PLIST_DST}"

if launchagent_load "${LABEL}" "${PLIST_DST}"; then
  log "repair: LaunchAgent loaded"
else
  log "ERROR: bootstrap failed — trying install_trading_bot_service.sh"
  if bash "${PROJECT_DIR}/scripts/install_trading_bot_service.sh"; then
    log "repair: recovered via install script"
  else
    log "ERROR: repair failed — run manually in Terminal.app:"
    log "  bash scripts/install_trading_bot_service.sh"
    log "  launchctl bootstrap $(launchagent_domain) ${PLIST_DST}"
    exit 1
  fi
fi

sleep 5
PIDS="$(pgrep -f "python.*${PROJECT_DIR}/main.py" || true)"
if [[ -n "${PIDS}" ]]; then
  log "repair: bot running pid=${PIDS//$'\n'/,}"
else
  log "repair: bot not visible yet — supervisor will kickstart within 60s"
fi

log "health: bash scripts/check_bot_health.sh"
