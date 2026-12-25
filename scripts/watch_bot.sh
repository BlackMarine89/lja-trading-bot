#!/usr/bin/env bash
# Simple live monitor — reads heartbeat + last status lines (no Streamlit).
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
HB="${ROOT}/data/live/heartbeat.json"
LOG="${ROOT}/logs/trading_bot.log"

clear 2>/dev/null || true
while true; do
  echo "════════════════════════════════════════════════════════"
  echo "  Bot monitor  $(date '+%Y-%m-%d %H:%M:%S')"
  echo "════════════════════════════════════════════════════════"
  if [[ -f "${HB}" ]]; then
    python3 - "${HB}" <<'PY'
import json, sys, time
from pathlib import Path
p = Path(sys.argv[1])
try:
    d = json.loads(p.read_text(encoding="utf-8"))
except Exception as e:
    print(f"  heartbeat: read error — {e}")
    sys.exit(0)
age = time.time() - float(d.get("updated_at") or 0)
mon = d.get("monitoring") or {}
ctr = mon.get("counters") or {}
ld = d.get("last_decision") or {}
print(f"  mode              {d.get('mode')}")
print(f"  cycle             {d.get('cycle')}")
print(f"  trading_active    {d.get('trading_active')}")
print(f"  warmup_left_s     {d.get('warmup_remaining_s')}")
print(f"  equity_idr        {d.get('equity_idr'):,.0f}" if d.get('equity_idr') else "  equity_idr        —")
print(f"  open_positions    {d.get('open_positions')}")
print(f"  heartbeat_age_s   {age:.0f}")
print(f"  last_pair         {mon.get('last_pair') or '—'}")
print(f"  last_event        {mon.get('last_event') or '—'}")
print(f"  last_reason       {mon.get('last_reason') or '—'}")
print(f"  gates: eval={ctr.get('pairs_evaluated',0)} qual={ctr.get('execution_qualified',0)} "
      f"blk={ctr.get('execution_blocked',0)} commit_ok={ctr.get('live_commit_success',0)}")
if ld:
    print(f"  decision: live_allow={ld.get('live_allow')} score={ld.get('final_live_score')} "
          f"reject={ld.get('reject_reason') or '-'}")
PY
  else
    echo "  heartbeat: waiting for ${HB} ..."
  fi
  echo "────────────────────────────────────────────────────────"
  echo "  Recent log lines:"
  if [[ -f "${LOG}" ]]; then
    grep -E '\[LIVE_STATUS\]|\[HEARTBEAT\]|\[LIVE_MONITOR\]|\[LIVE_COMMIT|\[LIVE POSITION\]|execution_qualified|execution_blocked|BOOT\]' "${LOG}" 2>/dev/null | tail -8 || tail -5 "${LOG}"
  else
    echo "  (no trading_bot.log yet)"
  fi
  echo "════════════════════════════════════════════════════════"
  sleep 5
done
