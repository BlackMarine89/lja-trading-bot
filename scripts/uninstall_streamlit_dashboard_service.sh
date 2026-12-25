#!/usr/bin/env bash
# Remove legacy Streamlit LaunchAgent (port 8503) if still loaded.
set -Eeuo pipefail
IFS=$'\n\t'

LABEL="com.jarvis.tradingdashboard.binance"
PLIST="${HOME}/Library/LaunchAgents/${LABEL}.plist"

if launchctl print "gui/$(id -u)/${LABEL}" >/dev/null 2>&1; then
  launchctl bootout "gui/$(id -u)/${LABEL}" 2>/dev/null || launchctl unload "${PLIST}" 2>/dev/null || true
  echo "Unloaded ${LABEL}"
else
  echo "LaunchAgent ${LABEL} not loaded"
fi

if [[ -f "${PLIST}" ]]; then
  rm -f "${PLIST}"
  echo "Removed ${PLIST}"
fi

pkill -f "streamlit run.*streamlit_app" 2>/dev/null || true
echo "Done — use HTML dashboard on port 8600"
