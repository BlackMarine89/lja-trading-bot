#!/usr/bin/env bash
# Restart HTML dashboard via launchd.
set -Eeuo pipefail
IFS=$'\n\t'

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LABEL="com.jarvis.htmldashboard.binance"
UID_NUM="$(id -u)"
DOMAIN="gui/${UID_NUM}"

# shellcheck source=scripts/lib/runtime_host_guard.sh
source "${PROJECT_DIR}/scripts/lib/runtime_host_guard.sh"
runtime_host_refuse_cursor_start

timestamp() {
  date "+%Y-%m-%d %H:%M:%S %z"
}

if ! launchctl print "${DOMAIN}/${LABEL}" >/dev/null 2>&1; then
  printf '[%s] LaunchAgent not loaded — run: bash scripts/install_html_dashboard_service.sh\n' "$(timestamp)" >&2
  exit 1
fi

printf '[%s] kickstart %s\n' "$(timestamp)" "${LABEL}"
launchctl kickstart -k "${DOMAIN}/${LABEL}"
sleep 4
pgrep -fl "dashboard/server.py" || \
  printf '[%s] html dashboard process not visible yet\n' "$(timestamp)" >&2
