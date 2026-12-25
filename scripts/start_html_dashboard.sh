#!/usr/bin/env bash
set -Eeuo pipefail
IFS=$'\n\t'

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SCRIPT_DIR="${PROJECT_DIR}/scripts"
LOG_DIR="${PROJECT_DIR}/logs"
LOCK_DIR="${PROJECT_DIR}/.run/html_dashboard.lock"
PID_FILE="${LOCK_DIR}/pid"
COOLDOWN_FILE="${PROJECT_DIR}/.run/last_html_dashboard_start_epoch"
STARTUP_COOLDOWN_S="${STARTUP_COOLDOWN_S:-10}"
PORT="${DASHBOARD_HTTP_PORT:-8600}"
SERVER="${PROJECT_DIR}/dashboard/server.py"

STARTUP_LOG="${LOG_DIR}/html_dashboard_startup.log"
STDOUT_LOG="${LOG_DIR}/html_dashboard_stdout.log"
STDERR_LOG="${LOG_DIR}/html_dashboard_stderr.log"

timestamp() {
  date "+%Y-%m-%d %H:%M:%S %z"
}

log() {
  printf '[%s] %s\n' "$(timestamp)" "$*" | tee -a "${STARTUP_LOG}" >/dev/null
}

fatal() {
  log "FATAL: $*"
  exit 1
}

_dashboard_listening_on_port() {
  local pid="$1"
  local port="$2"
  [[ -n "${pid}" && -n "${port}" ]] || return 1
  lsof -nP -a -p "${pid}" -iTCP:"${port}" -sTCP:LISTEN >/dev/null 2>&1
}

cleanup_stale_lock() {
  if [[ ! -d "${LOCK_DIR}" ]]; then
    return 0
  fi
  if [[ ! -f "${PID_FILE}" ]]; then
    log "stale html dashboard lock without PID, removing ${LOCK_DIR}"
    rm -rf "${LOCK_DIR}"
    return 0
  fi

  local lock_pid
  lock_pid="$(<"${PID_FILE}")"
  if [[ -z "${lock_pid}" ]]; then
    rm -rf "${LOCK_DIR}"
    return 0
  fi

  if kill -0 "${lock_pid}" 2>/dev/null; then
    if ps -p "${lock_pid}" -o command= 2>/dev/null | /usr/bin/grep -Fq "dashboard/server.py"; then
      if _dashboard_listening_on_port "${lock_pid}" "${PORT}"; then
        log "html dashboard already running on port ${PORT} (pid=${lock_pid}), exiting"
        exit 0
      fi
      log "stale lock pid=${lock_pid} not listening on port ${PORT}, removing lock"
    fi
  fi

  log "stale html dashboard lock pid=${lock_pid}, removing ${LOCK_DIR}"
  rm -rf "${LOCK_DIR}"
}

acquire_lock() {
  cleanup_stale_lock
  if ! mkdir "${LOCK_DIR}" 2>/dev/null; then
    fatal "cannot acquire html dashboard lock: ${LOCK_DIR}"
  fi
  echo "$$" > "${PID_FILE}"
}

release_lock() {
  rm -rf "${LOCK_DIR}" 2>/dev/null || true
}

trap release_lock EXIT INT TERM

respect_cooldown() {
  local now last
  now="$(date +%s)"
  if [[ -f "${COOLDOWN_FILE}" ]]; then
    last="$(<"${COOLDOWN_FILE}")"
    if [[ "${last}" =~ ^[0-9]+$ ]] && (( now - last < STARTUP_COOLDOWN_S )); then
      log "html dashboard startup cooldown active, exiting cleanly"
      exit 0
    fi
  fi
  echo "${now}" > "${COOLDOWN_FILE}"
}

ensure_single_instance() {
  local matches pid
  matches="$(pgrep -f "dashboard/server.py" || true)"
  if [[ -z "${matches}" ]]; then
    return 0
  fi
  while IFS= read -r pid; do
    [[ -z "${pid}" ]] && continue
    if _dashboard_listening_on_port "${pid}" "${PORT}"; then
      log "html dashboard already listening on port ${PORT} (pid=${pid}), exiting"
      exit 0
    fi
    log "stale html dashboard pid=${pid} not listening on port ${PORT} — stopping"
    kill "${pid}" 2>/dev/null || true
    sleep 1
    kill -0 "${pid}" 2>/dev/null && kill -9 "${pid}" 2>/dev/null || true
  done <<<"${matches}"
}

bootstrap_env() {
  export PATH="/opt/anaconda3/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:${PATH}"
  export PYTHONUNBUFFERED=1
  export DASHBOARD_HTTP_PORT="${PORT}"

  cd "${PROJECT_DIR}" || fatal "cannot cd to ${PROJECT_DIR}"
  [[ -f "${SERVER}" ]] || fatal "html dashboard server missing: ${SERVER}"

  if [[ -f "${PROJECT_DIR}/.env" ]]; then
    set -a
    # shellcheck disable=SC1091
    source "${PROJECT_DIR}/.env"
    set +a
  fi

  if [[ -f "/opt/anaconda3/etc/profile.d/conda.sh" ]]; then
    # shellcheck source=/dev/null
    source "/opt/anaconda3/etc/profile.d/conda.sh"
  fi

  if [[ -x "${PROJECT_DIR}/.venv/bin/python3" ]]; then
    export PATH="${PROJECT_DIR}/.venv/bin:${PATH}"
  fi

  command -v python3 >/dev/null 2>&1 || fatal "python3 executable not found"
}

main() {
  mkdir -p "${PROJECT_DIR}/.run" "${LOG_DIR}" "${PROJECT_DIR}/data/ops"
  touch "${STARTUP_LOG}"

  # shellcheck source=scripts/lib/runtime_host_guard.sh
  source "${SCRIPT_DIR}/lib/runtime_host_guard.sh"
  if runtime_host_is_cursor && [[ "${DASHBOARD_LAUNCHED_BY:-}" != "launchd" ]]; then
    fatal "html dashboard cannot start from Cursor — run: bash scripts/install_html_dashboard_service.sh from Terminal.app"
  fi

  : > "${STDOUT_LOG}"
  : > "${STDERR_LOG}"

  acquire_lock
  respect_cooldown
  ensure_single_instance
  bootstrap_env
  PORT="${DASHBOARD_HTTP_PORT:-8600}"

  log "launching html dashboard port=${PORT}"
  echo "$$" > "${PROJECT_DIR}/data/ops/html_dashboard.pid"

  PYTHON="${PROJECT_DIR}/.venv/bin/python3"
  if [[ ! -x "${PYTHON}" ]]; then
    PYTHON="$(command -v python3)"
  fi
  log "python=${PYTHON}"
  exec "${PYTHON}" "${SERVER}" >>"${STDOUT_LOG}" 2>>"${STDERR_LOG}"
}

main "$@"
