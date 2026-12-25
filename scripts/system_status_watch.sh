#!/usr/bin/env bash
# Live system status — runtime lock, heartbeat, burn-in KPI (for Cursor terminal).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
INTERVAL="${STATUS_WATCH_INTERVAL_S:-15}"

while true; do
  clear 2>/dev/null || true
  echo "══════════════════════════════════════════════════════════"
  echo "  JAVRIS SYSTEM STATUS  $(date '+%Y-%m-%d %H:%M:%S')"
  echo "══════════════════════════════════════════════════════════"
  echo ""
  echo "── Runtime authority (authoritative vs observer) ──"
  python3 - <<'PY'
from core.ops.runtime_authority import runtime_status_for_dashboard
ra = runtime_status_for_dashboard()
if ra.get("multi_runtime_detected"):
    print("  STATUS          COLLISION — multiple main.py runtimes")
elif ra.get("connected_to_owner"):
    print("  STATUS          OK — connected to runtime owner")
    print(f"  owner_pid       {ra.get('lock_owner_pid')}")
    print(f"  instance_id     {ra.get('lock_owner_instance_id')}")
else:
    print("  STATUS          no authoritative runtime / lock mismatch")
print(f"  authoritative   {ra.get('authoritative_count', 0)} main.py process(es)")
for p in (ra.get("authoritative_runtimes") or [])[:3]:
    print(f"    main PID {p.get('pid')} lock={'yes' if p.get('owns_lock') else 'no'}")
for p in (ra.get("observer_processes") or [])[:3]:
    print(f"    observer [{p.get('role')}] PID {p.get('pid')}")
PY
  echo ""
  echo "── Runtime lock (data/runtime/runtime.lock) ──"
  if [[ -f data/runtime/runtime.lock ]]; then
    python3 - <<'PY'
import json, os, time
from pathlib import Path
p = Path("data/runtime/runtime.lock")
d = json.loads(p.read_text(encoding="utf-8"))
pid = int(d.get("pid") or 0)
alive = False
if pid > 0:
    try:
        os.kill(pid, 0)
        alive = True
    except OSError:
        pass
age = time.time() - float(d.get("started_at") or 0)
print(f"  owner_instance  {d.get('instance_id')}")
print(f"  owner_pid       {pid}  alive={alive}")
print(f"  mode            {d.get('mode')}")
print(f"  lock_age_s      {age:.0f}")
PY
  else
    echo "  (no lock file)"
  fi
  echo ""
  echo "── Heartbeat (data/live/heartbeat.json) ──"
  if [[ -f data/live/heartbeat.json ]]; then
    python3 - <<'PY'
import json, time
from pathlib import Path
d = json.loads(Path("data/live/heartbeat.json").read_text(encoding="utf-8"))
age = time.time() - float(d.get("updated_at") or 0)
print(f"  mode            {d.get('mode')}")
print(f"  cycle           {d.get('cycle')}")
print(f"  trading_active  {d.get('trading_active')}")
print(f"  equity_idr      {d.get('equity_idr')}")
print(f"  heartbeat_age_s {age:.0f}")
PY
  else
    echo "  (waiting for bot heartbeat...)"
  fi
  echo ""
  echo "── Burn-in KPI summary ──"
  if [[ -f data/live/burnin_kpi_summary.json ]]; then
    python3 - <<'PY'
import json
from pathlib import Path
s = json.loads(Path("data/live/burnin_kpi_summary.json").read_text(encoding="utf-8"))
print(f"  status          {s.get('status')}")
print(f"  cycle           {s.get('cycle')}")
print(f"  blockers        {s.get('blockers')}")
PY
  else
    echo "  (no summary yet — run scripts/burnin_kpi_snapshot.py)"
  fi
  echo ""
  echo "  Refresh every ${INTERVAL}s — Ctrl+C to stop this monitor only"
  sleep "$INTERVAL"
done
