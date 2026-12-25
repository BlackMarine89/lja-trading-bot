#!/usr/bin/env bash
set -Eeuo pipefail
IFS=$'\n\t'

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LABEL="com.jarvis.htmldashboard.binance"
SERVER="${PROJECT_DIR}/dashboard/server.py"
PORT="${DASHBOARD_HTTP_PORT:-8600}"
STDOUT_LOG="${PROJECT_DIR}/logs/html_dashboard_stdout.log"
STDERR_LOG="${PROJECT_DIR}/logs/html_dashboard_stderr.log"

echo "== launchd status =="
if launchctl print "gui/$(id -u)/${LABEL}" >/dev/null 2>&1; then
  echo "LaunchAgent: loaded (auto-start on login/reboot)"
else
  echo "LaunchAgent: not loaded — run: bash scripts/install_html_dashboard_service.sh"
fi

echo "== process status =="
PIDS="$(pgrep -f "dashboard/server.py" || true)"
if [[ -n "${PIDS}" ]]; then
  echo "html dashboard pids: ${PIDS//$'\n'/, }"
else
  echo "html dashboard pids: none"
fi

echo "== HTTP probe =="
if curl -sf --max-time 3 "http://127.0.0.1:${PORT}/" >/dev/null 2>&1; then
  echo "html dashboard: ok url=http://127.0.0.1:${PORT}"
else
  echo "html dashboard: not responding on port ${PORT}"
fi

TS_IP="$(tailscale ip -4 2>/dev/null || true)"
if [[ -n "${TS_IP}" ]]; then
  echo "tailscale IP: ${TS_IP}"
  if curl -sf --max-time 3 "http://${TS_IP}:${PORT}/" >/dev/null 2>&1; then
    echo "iPad URL: http://${TS_IP}:${PORT}"
  else
    echo "iPad URL: http://${TS_IP}:${PORT} (not reachable — restart dashboard after plist update)"
  fi
fi

if curl -sf --max-time 3 "http://127.0.0.1:${PORT}/api/cockpit" >/dev/null 2>&1; then
  echo "cockpit API: ok"
else
  echo "cockpit API: not responding"
fi

echo "== log tails =="
[[ -f "${STDOUT_LOG}" ]] && /usr/bin/tail -n 3 "${STDOUT_LOG}" || echo "stdout log missing"
[[ -f "${STDERR_LOG}" ]] && /usr/bin/tail -n 3 "${STDERR_LOG}" || echo "stderr log missing"
