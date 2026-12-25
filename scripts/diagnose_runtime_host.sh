#!/usr/bin/env bash
# Show why install/start scripts allow or refuse this shell.
set -Eeuo pipefail
IFS=$'\n\t'

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=scripts/lib/runtime_host_guard.sh
source "${PROJECT_DIR}/scripts/lib/runtime_host_guard.sh"

echo "== runtime host diagnosis =="
echo "TERM_PROGRAM=${TERM_PROGRAM:-<empty>}"
echo "PPID=${PPID:-} cmd=$(ps -p "${PPID:-0}" -o command= 2>/dev/null || echo '?')"
echo "CURSOR_AGENT=${CURSOR_AGENT:-<empty>}"
echo "CURSOR_TRACE_ID=${CURSOR_TRACE_ID:-<empty>}"
echo "CURSOR_SESSION=${CURSOR_SESSION:-<empty>}"
if runtime_host_is_native_terminal; then
  echo "native_terminal=yes"
else
  echo "native_terminal=no"
fi
if reason="$(runtime_host_cursor_reason 2>/dev/null)"; then
  echo "cursor_reason=${reason}"
else
  echo "cursor_reason=<none>"
fi
if runtime_host_is_cursor; then
  echo "verdict=REFUSE (Cursor or non-native terminal)"
  exit 1
fi
echo "verdict=ALLOW (safe to install/restart services)"
exit 0
