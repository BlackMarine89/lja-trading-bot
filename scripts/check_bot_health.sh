#!/usr/bin/env bash
set -Eeuo pipefail
IFS=$'\n\t'

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LABEL="com.jarvis.tradingbot.binance"
RUNTIME_STATE="${PROJECT_DIR}/data/live/runtime_state.json"
LEGACY_RUNTIME_STATE="${PROJECT_DIR}/data/runtime_state.json"
LOCK_PID_FILE="${PROJECT_DIR}/.run/tradingbot.lock/pid"
STDOUT_LOG="${PROJECT_DIR}/logs/stdout.log"
STDERR_LOG="${PROJECT_DIR}/logs/stderr.log"

echo "== launchd status =="
if launchctl print "gui/$(id -u)/${LABEL}" >/dev/null 2>&1; then
  echo "LaunchAgent: loaded"
else
  echo "LaunchAgent: not loaded"
fi

echo "== process status =="
PIDS="$(pgrep -f "python.*${PROJECT_DIR}/main.py" || true)"
if [[ -n "${PIDS}" ]]; then
  echo "bot pids: ${PIDS//$'\n'/, }"
else
  echo "bot pids: none"
fi

echo "== lock status =="
if [[ -f "${LOCK_PID_FILE}" ]]; then
  LOCK_PID="$(<"${LOCK_PID_FILE}")"
  echo "lock pid: ${LOCK_PID}"
  if [[ -n "${LOCK_PID}" ]] && ! kill -0 "${LOCK_PID}" 2>/dev/null; then
    echo "WARNING: stale shell lock (pid ${LOCK_PID} not running) — run: bash scripts/repair_trading_bot_service.sh"
  fi
else
  echo "lock pid: missing"
fi

RUNTIME_LOCK="${PROJECT_DIR}/data/runtime/runtime.lock"
if [[ -f "${RUNTIME_LOCK}" ]]; then
  RUNTIME_PID="$(python3 - <<'PY' "${RUNTIME_LOCK}"
import json, sys
from pathlib import Path
try:
    print(int(json.loads(Path(sys.argv[1]).read_text()).get("pid") or 0))
except Exception:
    print(0)
PY
)"
  if [[ "${RUNTIME_PID}" -gt 0 ]] && ! kill -0 "${RUNTIME_PID}" 2>/dev/null; then
    echo "WARNING: stale runtime.lock (pid ${RUNTIME_PID} not running) — run: bash scripts/repair_trading_bot_service.sh"
  elif [[ "${RUNTIME_PID}" -gt 0 ]]; then
    LOCK_AGE="$(python3 - <<'PY' "${RUNTIME_LOCK}"
import json, sys, time
from pathlib import Path
try:
    obj = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    started = float(obj.get("started_at") or 0)
    if started > 0:
        print(round(time.time() - started, 1))
except Exception:
    pass
PY
)"
    if [[ -n "${LOCK_AGE}" ]]; then
      echo "runtime lock age_s: ${LOCK_AGE} (pid ${RUNTIME_PID})"
    fi
  fi
fi

if ! launchctl print "gui/$(id -u)/${LABEL}" >/dev/null 2>&1; then
  echo "WARNING: LaunchAgent not loaded — run: bash scripts/repair_trading_bot_service.sh"
fi

echo "== supervisor status =="
SUP_LABEL="com.jarvis.botsupervisor.binance"
if launchctl print "gui/$(id -u)/${SUP_LABEL}" >/dev/null 2>&1; then
  echo "supervisor LaunchAgent: loaded"
else
  echo "supervisor LaunchAgent: not loaded (run install_trading_bot_service.sh)"
fi

echo "== runtime_state validity =="
RT="${RUNTIME_STATE}"
[[ -f "${RT}" ]] || RT="${LEGACY_RUNTIME_STATE}"
if [[ ! -f "${RT}" ]]; then
  echo "runtime_state: missing (${RUNTIME_STATE})"
  exit 2
fi
python3 - <<'PY' "${RT}"
import json
import pathlib
import sys
import time
p = pathlib.Path(sys.argv[1])
with p.open("r", encoding="utf-8") as f:
    obj = json.load(f)
if not isinstance(obj, dict):
    raise SystemExit("runtime_state root is not object")
cycle = obj.get("cycle")
updated = obj.get("updated_at")
age = None
if updated is not None:
    try:
        age = round(time.time() - float(updated), 1)
    except (TypeError, ValueError):
        pass
print(f"runtime_state: ok cycle={cycle} age_s={age}")
if age is not None and age > 240:
    lock_path = pathlib.Path(sys.argv[1]).resolve().parents[1] / "runtime" / "runtime.lock"
    lock_age = None
    if lock_path.is_file():
        try:
            lock = json.loads(lock_path.read_text(encoding="utf-8"))
            started = float(lock.get("started_at") or 0)
            if started > 0:
                lock_age = round(time.time() - started, 1)
        except Exception:
            pass
    if lock_age is not None and lock_age < 900:
        print(f"NOTE: runtime_state stale but bot booting (lock age_s={lock_age}) — wait for cycle 1")
    else:
        print("WARNING: runtime_state stale >4m — bot may be stuck")
PY

echo "== log tails =="
[[ -f "${STDOUT_LOG}" ]] && /usr/bin/tail -n 5 "${STDOUT_LOG}" || echo "stdout log missing"
[[ -f "${STDERR_LOG}" ]] && /usr/bin/tail -n 5 "${STDERR_LOG}" || echo "stderr log missing"
