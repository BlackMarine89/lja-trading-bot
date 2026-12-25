#!/usr/bin/env bash
# macOS supervisor — keeps trading bot under launchd alive; restarts on crash or stale cycles.
set -Eeuo pipefail
IFS=$'\n\t'

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LABEL="com.jarvis.tradingbot.binance"
RUNTIME_STATE="${PROJECT_DIR}/data/live/runtime_state.json"
LEGACY_RUNTIME_STATE="${PROJECT_DIR}/data/runtime_state.json"
RUNTIME_LOCK="${PROJECT_DIR}/data/runtime/runtime.lock"
LOG="${PROJECT_DIR}/data/ops/bot_supervisor.log"
INTERVAL_S="${BOT_SUPERVISOR_INTERVAL_S:-60}"
STALE_S="${BOT_SUPERVISOR_STALE_S:-900}"
BOOT_GRACE_S="${BOT_SUPERVISOR_BOOT_GRACE_S:-900}"
MIN_LOCK_BOOT_S="${BOT_SUPERVISOR_MIN_LOCK_BOOT_S:-300}"

mkdir -p "${PROJECT_DIR}/data/ops"
touch "${LOG}"

log() {
  printf '[%s] %s\n' "$(date '+%Y-%m-%d %H:%M:%S %z')" "$*" >>"${LOG}"
}

launchd_loaded() {
  launchctl print "gui/$(id -u)/${LABEL}" >/dev/null 2>&1
}

kickstart_bot() {
  launchctl kickstart -k "gui/$(id -u)/${LABEL}" >>"${LOG}" 2>&1 || true
}

runtime_age_s() {
  local path="${RUNTIME_STATE}"
  [[ -f "${path}" ]] || path="${LEGACY_RUNTIME_STATE}"
  [[ -f "${path}" ]] || return 1
  python3 - <<'PY' "${path}"
import json, sys, time
from pathlib import Path
p = Path(sys.argv[1])
try:
    obj = json.loads(p.read_text(encoding="utf-8"))
except Exception:
    print(-1)
    raise SystemExit(0)
ts = obj.get("updated_at")
if ts is not None:
    try:
        print(max(0.0, time.time() - float(ts)))
        raise SystemExit(0)
    except (TypeError, ValueError):
        pass
try:
    print(max(0.0, time.time() - p.stat().st_mtime))
except OSError:
    print(-1)
PY
}

runtime_boot_grace() {
  local path="${RUNTIME_STATE}"
  [[ -f "${path}" ]] || path="${LEGACY_RUNTIME_STATE}"
  [[ -f "${path}" ]] || return 1
  python3 - <<'PY' "${path}"
import json, sys
from pathlib import Path
p = Path(sys.argv[1])
try:
    obj = json.loads(p.read_text(encoding="utf-8"))
except Exception:
    print(0)
    raise SystemExit(0)
cycle = int(obj.get("cycle") or 0)
boot = str(obj.get("boot_phase") or "").strip()
if cycle == 0 or boot:
    print(1)
else:
    print(0)
PY
}

bot_lock_matches_process() {
  [[ -f "${RUNTIME_LOCK}" ]] || return 1
  local lock_pid=""
  lock_pid="$(python3 - <<'PY' "${RUNTIME_LOCK}"
import json, sys
from pathlib import Path
try:
    obj = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    print(int(obj.get("pid") or 0))
except Exception:
    print(0)
PY
)"
  [[ "${lock_pid}" -gt 0 ]] || return 1
  kill -0 "${lock_pid}" 2>/dev/null
}

lock_age_s() {
  [[ -f "${RUNTIME_LOCK}" ]] || return 1
  python3 - <<'PY' "${RUNTIME_LOCK}"
import json, sys, time
from pathlib import Path
try:
    obj = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    started = float(obj.get("started_at") or 0)
    if started > 0:
        print(int(max(0.0, time.time() - started)))
        raise SystemExit(0)
except Exception:
    pass
print(-1)
PY
}

lock_pid_matches_running_bot() {
  local pids="$1"
  [[ -f "${RUNTIME_LOCK}" ]] || return 1
  local lock_pid=""
  lock_pid="$(python3 - <<'PY' "${RUNTIME_LOCK}"
import json, sys
from pathlib import Path
try:
    print(int(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")).get("pid") or 0))
except Exception:
    print(0)
PY
)"
  [[ "${lock_pid}" -gt 0 ]] || return 1
  echo "${pids}" | grep -qw "${lock_pid}"
}

main_loop() {
  local STALE_TRIES=0 LAST_STALE_PIDS=""
  log "supervisor start pid=$$ interval=${INTERVAL_S}s stale=${STALE_S}s boot_grace=${BOOT_GRACE_S}s"
  while true; do
    if [[ -x "${PROJECT_DIR}/.venv/bin/python" ]]; then
      "${PROJECT_DIR}/.venv/bin/python" "${PROJECT_DIR}/scripts/check_ups_power.py" >>"${LOG}" 2>&1 || true
    else
      python3 "${PROJECT_DIR}/scripts/check_ups_power.py" >>"${LOG}" 2>&1 || true
    fi
    if ! launchd_loaded; then
      log "ALERT LaunchAgent ${LABEL} not loaded — run: bash scripts/install_trading_bot_service.sh"
    else
      local pids=""
      pids="$(pgrep -f "python.*${PROJECT_DIR}/main.py" || true)"
      if [[ -z "${pids}" ]]; then
        local lock_age=""
        lock_age="$(lock_age_s || echo -1)"
        if [[ "${lock_age}" =~ ^[0-9]+$ ]] && (( lock_age < MIN_LOCK_BOOT_S )); then
          log "SKIP restart missing_bot lock_boot_grace lock_age=${lock_age}s min=${MIN_LOCK_BOOT_S}s"
        else
          log "RESTART bot process missing — arming exchange SL/TP then kickstart ${LABEL}"
          if [[ -x "${PROJECT_DIR}/.venv/bin/python" ]]; then
            "${PROJECT_DIR}/.venv/bin/python" "${PROJECT_DIR}/scripts/arm_exchange_sltp.py" --source supervisor >>"${LOG}" 2>&1 || true
          else
            python3 "${PROJECT_DIR}/scripts/arm_exchange_sltp.py" --source supervisor >>"${LOG}" 2>&1 || true
          fi
          kickstart_bot
        fi
      else
        local age=""
        age="$(runtime_age_s || echo -1)"
        if [[ "${age}" != "-1" && "${age}" =~ ^[0-9.]+$ ]]; then
          local age_i="${age%%.*}"
          if (( age_i > STALE_S )); then
            local grace="0"
            grace="$(runtime_boot_grace || echo 0)"
            local lock_age=""
            lock_age="$(lock_age_s || echo -1)"
            if lock_pid_matches_running_bot "${pids}" \
              && [[ "${lock_age}" =~ ^[0-9]+$ ]] \
              && (( lock_age < BOOT_GRACE_S )); then
              log "SKIP stale restart lock_boot_grace lock_age=${lock_age}s state_age=${age_i}s pid=${pids//$'\n'/,}"
            elif [[ "${grace}" == "1" && age_i -lt BOOT_GRACE_S ]] && bot_lock_matches_process; then
              log "SKIP stale restart boot_grace age=${age_i}s pid=${pids//$'\n'/,} lock_ok"
            else
              log "RESTART runtime stale age=${age_i}s pid=${pids//$'\n'/,} — kickstart ${LABEL}"
              # 10 Okt 2026: rekam tumpukan semua utas SEBELUM memulai ulang (faulthandler di main.py: SIGUSR1 -> logs/stacks.log)
              if [[ "${pids}" != "${LAST_STALE_PIDS:-}" ]]; then STALE_TRIES=0; fi
              if (( STALE_TRIES == 0 )); then
                for p in ${pids}; do kill -USR1 "${p}" 2>/dev/null || true; done
                sleep 3
                { echo "--- tumpukan saat runtime stale age=${age_i}s pid=${pids//$'\n'/,} $(date '+%F %T') ---"; tail -n 400 "${PROJECT_DIR}/logs/stacks.log" 2>/dev/null; } >>"${PROJECT_DIR}/data/ops/stale_stacks.log" 2>&1 || true
              fi
              STALE_TRIES=$(( STALE_TRIES + 1 )); LAST_STALE_PIDS="${pids}"
              if (( STALE_TRIES > 2 )); then
                log "KILL -9 pid=${pids//$'\n'/,} (kickstart gagal ${STALE_TRIES}x, proses macet)"
                for p in ${pids}; do kill -9 "${p}" 2>/dev/null || true; done
                STALE_TRIES=0
              else
                kickstart_bot
              fi
            fi
          fi
        fi
      fi
    fi
    sleep "${INTERVAL_S}" || sleep 60
  done
}

main_loop "$@"
