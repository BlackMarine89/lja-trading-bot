#!/usr/bin/env bash
# Refuse trading-bot startup from Cursor IDE / agent shells (child dies when shell exits).

runtime_host_is_native_terminal() {
  case "${TERM_PROGRAM:-}" in
    Apple_Terminal|iTerm.app|iTerm2|WarpTerminal|ghostty|WezTerm|Alacritty|Hyper|kitty) return 0 ;;
  esac
  # macOS Terminal.app sometimes leaves TERM_PROGRAM empty; detect via shell parent.
  local ppid="${PPID:-0}"
  local pcmd=""
  pcmd="$(ps -p "${ppid}" -o command= 2>/dev/null || true)"
  if [[ "${pcmd}" == *"/Terminal.app/"* || "${pcmd}" == *"iTerm.app"* || "${pcmd}" == *"iTerm2"* ]]; then
    return 0
  fi
  return 1
}

runtime_host_cursor_reason() {
  if [[ -n "${CURSOR_TRACE_ID:-}" ]]; then echo "CURSOR_TRACE_ID set"; return 0; fi
  if [[ -n "${CURSOR_AGENT:-}" ]]; then echo "CURSOR_AGENT set"; return 0; fi
  if [[ -n "${__CURSOR_SANDBOX_ENV_RESTORE:-}" ]]; then echo "__CURSOR_SANDBOX_ENV_RESTORE set"; return 0; fi
  if [[ "${CURSOR_SESSION:-}" == "1" ]]; then echo "CURSOR_SESSION=1"; return 0; fi
  case "${TERM_PROGRAM:-}" in
    [Cc]ursor) echo "TERM_PROGRAM=${TERM_PROGRAM}"; return 0 ;;
  esac
  local pid="${PPID:-0}"
  local depth=0
  while [[ "${pid}" -gt 1 && "${depth}" -lt 32 ]]; do
    local cmd=""
    cmd="$(ps -p "${pid}" -o command= 2>/dev/null || true)"
    if [[ "${cmd}" == *"__CURSOR_SANDBOX"* ]]; then
      echo "ancestor __CURSOR_SANDBOX pid=${pid}"
      return 0
    fi
    if [[ "${cmd}" == *"/Cursor.app/"* || "${cmd}" == *"Cursor Helper"* ]]; then
      echo "ancestor Cursor pid=${pid}"
      return 0
    fi
    pid="$(ps -p "${pid}" -o ppid= 2>/dev/null | tr -d ' ' || echo 0)"
    depth=$((depth + 1))
  done
  return 1
}

runtime_host_is_cursor() {
  if [[ "${TRADING_BOT_LAUNCHED_BY:-}" == "launchd" ]]; then
    return 1
  fi
  # Real Terminal.app / iTerm — always allow (even if Cursor env vars leaked into profile).
  if runtime_host_is_native_terminal; then
    return 1
  fi
  if [[ "${TRADING_BOT_ALLOW_OPERATOR:-}" == "1" ]]; then
    return 1
  fi
  if runtime_host_cursor_reason >/dev/null; then
    return 0
  fi
  return 1
}

runtime_host_refuse_cursor_start() {
  if ! runtime_host_is_cursor; then
    return 0
  fi

  local log_fn="${1:-}"
  local reason=""
  reason="$(runtime_host_cursor_reason 2>/dev/null || echo "cursor host detected")"
  local msg="REFUSED: trading bot cannot start from Cursor (process terminates when the IDE shell exits). Detected: ${reason}. Open the macOS Terminal.app app (not Cursor's terminal panel) and run: bash scripts/install_trading_bot_service.sh — or set TRADING_BOT_ALLOW_OPERATOR=1 if you are sure this is a real terminal."
  if [[ -n "${log_fn}" ]]; then
    printf '[%s] FATAL: %s\n' "$(date '+%Y-%m-%d %H:%M:%S %z')" "${msg}" >>"${log_fn}"
  fi
  printf 'FATAL: %s\n' "${msg}" >&2
  exit 1
}
