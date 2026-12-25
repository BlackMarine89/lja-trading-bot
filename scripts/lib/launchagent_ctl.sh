#!/usr/bin/env bash
# Shared launchctl helpers — tolerate macOS bootout I/O errors and retry bootstrap.

launchagent_domain() {
  echo "gui/$(id -u)"
}

launchagent_unload() {
  local label="$1"
  local plist_path="$2"
  local domain
  domain="$(launchagent_domain)"
  launchctl bootout "${domain}/${label}" >/dev/null 2>&1 || true
  launchctl bootout "${domain}" "${plist_path}" >/dev/null 2>&1 || true
  # Do NOT launchctl disable here — leaves a ghost "disabled" entry that causes
  # "Bootstrap failed: 5: Input/output error" on the next bootstrap.
}

launchagent_enable() {
  local label="$1"
  local domain
  domain="$(launchagent_domain)"
  launchctl enable "${domain}/${label}" >/dev/null 2>&1 || true
}

launchagent_load() {
  local label="$1"
  local plist_path="$2"
  local domain
  domain="$(launchagent_domain)"

  launchagent_unload "${label}" "${plist_path}"
  sleep 1
  launchagent_enable "${label}"

  if launchctl bootstrap "${domain}" "${plist_path}" >/dev/null 2>&1; then
    launchagent_enable "${label}"
    launchctl kickstart -k "${domain}/${label}" >/dev/null 2>&1 || true
    return 0
  fi

  # Ghost disabled entry or stale registration — enable then retry bootstrap.
  launchagent_unload "${label}" "${plist_path}"
  sleep 2
  launchagent_enable "${label}"

  if launchctl bootstrap "${domain}" "${plist_path}" 2>/dev/null; then
    launchagent_enable "${label}"
    launchctl kickstart -k "${domain}/${label}" >/dev/null 2>&1 || true
    return 0
  fi

  # Already registered — kickstart only.
  if launchctl print "${domain}/${label}" >/dev/null 2>&1; then
    launchagent_enable "${label}"
    if launchctl kickstart -k "${domain}/${label}" >/dev/null 2>&1; then
      return 0
    fi
  fi

  return 1
}

launchagent_cleanup_stale_bot_lock() {
  local project_dir="$1"
  local lock_dir="${project_dir}/.run/tradingbot.lock"
  local pid_file="${lock_dir}/pid"
  local runtime_lock="${project_dir}/data/runtime/runtime.lock"

  if [[ -f "${pid_file}" ]]; then
    local lock_pid=""
    lock_pid="$(<"${pid_file}")"
    if [[ -z "${lock_pid}" ]] || ! kill -0 "${lock_pid}" 2>/dev/null; then
      rm -rf "${lock_dir}" 2>/dev/null || true
    fi
  fi

  if [[ -f "${runtime_lock}" ]]; then
    local runtime_pid=""
    runtime_pid="$(python3 - <<'PY' "${runtime_lock}"
import json, sys
from pathlib import Path
try:
    print(int(json.loads(Path(sys.argv[1]).read_text()).get("pid") or 0))
except Exception:
    print(0)
PY
)"
    if [[ "${runtime_pid}" -le 0 ]] || ! kill -0 "${runtime_pid}" 2>/dev/null; then
      rm -f "${runtime_lock}" 2>/dev/null || true
    fi
  fi
}
