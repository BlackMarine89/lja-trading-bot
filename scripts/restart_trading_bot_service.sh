#!/usr/bin/env bash
# Restart bot via launchd (safe outside Cursor; refuses inside Cursor IDE shell).
set -Eeuo pipefail
IFS=$'\n\t'

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LABEL="com.jarvis.tradingbot.binance"
UID_NUM="$(id -u)"
DOMAIN="gui/${UID_NUM}"

# shellcheck source=scripts/lib/runtime_host_guard.sh
source "${PROJECT_DIR}/scripts/lib/runtime_host_guard.sh"
runtime_host_refuse_cursor_start

timestamp() {
  date "+%Y-%m-%d %H:%M:%S %z"
}

if ! launchctl print "${DOMAIN}/${LABEL}" >/dev/null 2>&1; then
  printf '[%s] LaunchAgent not loaded — run: bash scripts/install_trading_bot_service.sh\n' "$(timestamp)" >&2
  exit 1
fi

printf '[%s] kickstart %s\n' "$(timestamp)" "${LABEL}"
launchctl kickstart -k "${DOMAIN}/${LABEL}"
sleep 5
pgrep -fl "python.*${PROJECT_DIR}/main.py" || printf '[%s] bot process not visible yet\n' "$(timestamp)" >&2
