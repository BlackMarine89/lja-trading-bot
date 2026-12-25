#!/usr/bin/env bash
# Periodic consensus architecture evaluation — append-only log.
set -Eeuo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOG="${ROOT}/logs/consensus_periodic_eval.log"
PY="${ROOT}/.venv/bin/python"
INTERVAL="${CONSENSUS_EVAL_INTERVAL_SEC:-300}"

cd "${ROOT}"
mkdir -p "${ROOT}/logs"

log_section() {
  printf '\n===== %s =====\n' "$(date '+%Y-%m-%d %H:%M:%S %z')"
}

bot_status() {
  local pid hb
  pid="$(pgrep -f "${ROOT}/main.py" 2>/dev/null | head -1 || true)"
  echo "BOT pid=${pid:-none}"
  if [[ -f "${ROOT}/data/live/heartbeat.json" ]]; then
    "${PY}" - <<'PY' "${ROOT}/data/live/heartbeat.json"
import json, sys, time
p = sys.argv[1]
try:
    d = json.load(open(p))
    age = time.time() - float(d.get("updated_at") or 0)
    mon = d.get("monitoring") or {}
    ctr = mon.get("counters") or {}
    ld = d.get("last_decision") or {}
    print(
        f"HEARTBEAT cycle={d.get('cycle')} trading_active={d.get('trading_active')} "
        f"open={d.get('open_positions')} equity={d.get('equity_idr')} age_s={age:.0f}"
    )
    print(
        f"COUNTERS eval={ctr.get('pairs_evaluated',0)} qual={ctr.get('execution_qualified',0)} "
        f"blk={ctr.get('execution_blocked',0)} commit={ctr.get('live_commit_success',0)} "
        f"fallback={ctr.get('consensus_fallback',0)}"
    )
    if ld:
        print(
            f"LAST_DECISION pair={ld.get('pair')} live_allow={ld.get('live_allow')} "
            f"consensus={ld.get('consensus_score')} live_score={ld.get('final_live_score')}"
        )
except Exception as e:
    print(f"HEARTBEAT read_error={e}")
PY
  fi
}

recent_bot_events() {
  local tlog="${ROOT}/logs/trading_bot.log"
  if [[ -f "${tlog}" ]]; then
    echo "--- recent bot events ---"
    grep -E "CONSENSUS|consensus_fallback|CONSENSUS_CONT|CONSENSUS_RANKING|execution_qualified|HIGH ATR|WOULD OPEN" "${tlog}" 2>/dev/null | tail -8 || echo "(no consensus events yet)"
  fi
}

run_trial() {
  echo "--- consensus trial (dry-run) ---"
  "${PY}" "${ROOT}/scripts/consensus_trial.py" --max-pairs 10 2>&1 \
    | grep -vE "CORRUPTED|HISTORICAL_SANITIZER|LOG_PROFILE|LOG_WARNING|terminal_memory|LIVE ENGINE" \
    || true
}

{
  log_section
  bot_status
  recent_bot_events
  run_trial
} >> "${LOG}" 2>&1

echo "[consensus_periodic_eval] tick appended to ${LOG}"
