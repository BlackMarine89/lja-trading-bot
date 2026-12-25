#!/usr/bin/env bash
set -Eeuo pipefail
IFS=$'\n\t'

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SCRIPT_DIR="${PROJECT_DIR}/scripts"
LOG_DIR="${PROJECT_DIR}/logs"
RUNTIME_STATE_PATH="${PROJECT_DIR}/data/live/runtime_state.json"
LEGACY_RUNTIME_STATE_PATH="${PROJECT_DIR}/data/runtime_state.json"
MAIN_PY="${PROJECT_DIR}/main.py"
LOCK_DIR="${PROJECT_DIR}/.run/tradingbot.lock"
PID_FILE="${LOCK_DIR}/pid"
METADATA_FILE="${LOCK_DIR}/meta"
COOLDOWN_FILE="${PROJECT_DIR}/.run/last_start_epoch"
STARTUP_COOLDOWN_S="${STARTUP_COOLDOWN_S:-10}"

mkdir -p "${PROJECT_DIR}/.run" "${LOG_DIR}"
STARTUP_LOG="${LOG_DIR}/startup.log"
STDOUT_LOG="${LOG_DIR}/stdout.log"
STDERR_LOG="${LOG_DIR}/stderr.log"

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

seed_runtime_state_if_missing() {
  if [[ -f "${RUNTIME_STATE_PATH}" ]]; then
    return 0
  fi
  mkdir -p "$(dirname "${RUNTIME_STATE_PATH}")"
  log "seeding empty runtime_state at ${RUNTIME_STATE_PATH}"
  python3 - <<'PY' "${RUNTIME_STATE_PATH}" || fatal "failed to seed runtime_state"
import json
import pathlib
import sys
import time

p = pathlib.Path(sys.argv[1])
now = time.time()
payload = {
    "schema_version": 1,
    "updated_at": now,
    "cycle": 0,
    "cycle_duration_s": 0.0,
    "bot_started_at": now,
    "bot_uptime_s": 0.0,
    "mode": "bootstrapping",
    "exchange_ready": False,
    "api_healthy": True,
    "open_positions_engine": 0,
    "open_positions_risk": 0,
    "pairs_tracked": 0,
    "positions": [],
    "alerts": [],
    "trading_paused": False,
    "trading_pause_reason": "",
}
p.write_text(json.dumps(payload, indent=2), encoding="utf-8")
print("runtime_state_seeded")
PY
}

validate_runtime_state() {
  if [[ ! -f "${RUNTIME_STATE_PATH}" ]]; then
    if [[ -f "${LEGACY_RUNTIME_STATE_PATH}" ]]; then
      log "live runtime_state missing; falling back to ${LEGACY_RUNTIME_STATE_PATH}"
      RUNTIME_STATE_PATH="${LEGACY_RUNTIME_STATE_PATH}"
    else
      fatal "runtime_state missing: ${RUNTIME_STATE_PATH}"
    fi
  fi
  python3 - <<'PY' "${RUNTIME_STATE_PATH}" || exit 1
import json
import pathlib
import sys
p = pathlib.Path(sys.argv[1])
try:
    with p.open("r", encoding="utf-8") as f:
        obj = json.load(f)
except Exception as exc:
    print(f"runtime_state_invalid: {exc}")
    sys.exit(1)
if not isinstance(obj, dict):
    print("runtime_state_invalid: root must be object")
    sys.exit(1)
print("runtime_state_ok")
PY
}

cleanup_stale_lock() {
  if [[ ! -d "${LOCK_DIR}" ]]; then
    return 0
  fi
  if [[ ! -f "${PID_FILE}" ]]; then
    log "stale lock without PID detected, removing ${LOCK_DIR}"
    rm -rf "${LOCK_DIR}"
    return 0
  fi

  local lock_pid
  lock_pid="$(<"${PID_FILE}")"
  if [[ -z "${lock_pid}" ]]; then
    log "empty lock PID detected, removing ${LOCK_DIR}"
    rm -rf "${LOCK_DIR}"
    return 0
  fi

  if kill -0 "${lock_pid}" 2>/dev/null; then
    if ps -p "${lock_pid}" -o command= 2>/dev/null | /usr/bin/grep -Fq "${PROJECT_DIR}/main.py"; then
      log "existing bot process is active (pid=${lock_pid}), exiting"
      exit 0
    fi
  fi

  log "stale lock detected for pid=${lock_pid}, removing ${LOCK_DIR}"
  rm -rf "${LOCK_DIR}"
}

acquire_lock() {
  cleanup_stale_lock
  if ! mkdir "${LOCK_DIR}" 2>/dev/null; then
    fatal "cannot acquire lock: ${LOCK_DIR}"
  fi
  echo "$$" > "${PID_FILE}"
  cat > "${METADATA_FILE}" <<EOF
started_at=$(timestamp)
host=$(hostname)
pid=$$
EOF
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
      log "startup cooldown active ($((${STARTUP_COOLDOWN_S} - (now - last)))s left), exiting cleanly"
      exit 0
    fi
  fi
  echo "${now}" > "${COOLDOWN_FILE}"
}

ensure_single_instance() {
  local matches
  matches="$(pgrep -f "python.*${PROJECT_DIR}/main.py" || true)"
  if [[ -n "${matches}" ]]; then
    log "existing python main.py process detected: ${matches//$'\n'/,}; exiting"
    exit 0
  fi
}

bootstrap_python() {
  export PATH="/opt/anaconda3/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:${PATH}"
  export PYTHONUNBUFFERED=1
  if [[ -f "/opt/anaconda3/etc/profile.d/conda.sh" ]]; then
    # shellcheck source=/dev/null
    source "/opt/anaconda3/etc/profile.d/conda.sh"
  fi

  if [[ -n "${TRADING_BOT_CONDA_ENV:-}" ]]; then
    conda activate "${TRADING_BOT_CONDA_ENV}" || fatal "failed to activate conda env: ${TRADING_BOT_CONDA_ENV}"
  elif [[ -n "${CONDA_DEFAULT_ENV:-}" ]]; then
    log "using existing conda env: ${CONDA_DEFAULT_ENV}"
  elif [[ -x "${PROJECT_DIR}/.venv/bin/python" ]]; then
    export PATH="${PROJECT_DIR}/.venv/bin:${PATH}"
  fi

  command -v python >/dev/null 2>&1 || fatal "python executable not found in PATH"
}

# PATCH FD (21 Sep 2026) — naikkan soft limit file descriptor.
# Bot membuka 275 FD (scipy/pandas/sklearn .so + koneksi WS) sedangkan
# soft limit default macOS 256 -> FD_MONITOR melaporkan CRITICAL 108%.
# Hard limit di mesin ini 'unlimited'; naikkan soft ke 4096, fail-safe kalau gagal.
_patch_fd_limit() {
  _target=4096
  _hard="$(ulimit -Hn 2>/dev/null || echo unlimited)"
  if [[ "$_hard" != "unlimited" && "$_hard" =~ ^[0-9]+$ && "$_hard" -lt "$_target" ]]; then
    _target="$_hard"
  fi
  ulimit -n "$_target" 2>/dev/null || true
  log "fd soft limit sekarang=$(ulimit -n 2>/dev/null || echo unknown) (target=$_target)"
}

main() {
  cd "${PROJECT_DIR}" || fatal "cannot cd to ${PROJECT_DIR}"
  _patch_fd_limit
  [[ -f "${MAIN_PY}" ]] || fatal "main.py not found: ${MAIN_PY}"

  # shellcheck source=scripts/lib/runtime_host_guard.sh
  source "${SCRIPT_DIR}/lib/runtime_host_guard.sh"
  runtime_host_refuse_cursor_start "${STARTUP_LOG}"

  : > "${STDOUT_LOG}"
  touch "${STARTUP_LOG}"
  {
    printf '\n--- bot start %s launcher_pid=%s ---\n' "$(timestamp)" "$$"
  } >>"${STDERR_LOG}" 2>/dev/null || true

  acquire_lock
  respect_cooldown
  ensure_single_instance
  bootstrap_python
  seed_runtime_state_if_missing
  validate_runtime_state | tee -a "${STARTUP_LOG}" >/dev/null

  log "startup validated; launching bot"
  log "project_dir=${PROJECT_DIR}"
  log "runtime_state=${RUNTIME_STATE_PATH}"
  log "python=$(command -v python)"
  log "pid=$$"

  mkdir -p "${PROJECT_DIR}/data/ops"
  echo "$$" > "${PROJECT_DIR}/data/ops/bot.pid"

  if python "${MAIN_PY}" >>"${STDOUT_LOG}" 2>>"${STDERR_LOG}"; then
    exit 0
  fi
  ec=$?
  {
    printf '--- bot exit code=%s at %s launcher_pid=%s ---\n' "${ec}" "$(timestamp)" "$$"
  } >>"${STDERR_LOG}" 2>/dev/null || true
  printf '[%s] main.py exited code=%s launcher_pid=%s\n' "$(timestamp)" "${ec}" "$$" \
    >>"${LOG_DIR}/fatal.log" 2>/dev/null || true
  exit "${ec}"
}

main "$@"
