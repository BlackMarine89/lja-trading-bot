#!/usr/bin/env bash
# Start 50-trade forensic experiment (no bot code deploy needed — state file hot-loads).
set -Eeuo pipefail
IFS=$'\n\t'

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${PROJECT_DIR}"

timestamp() {
  date "+%Y-%m-%d %H:%M:%S %z"
}

log() {
  printf '[%s] %s\n' "$(timestamp)" "$*"
}

if [[ -f "${PROJECT_DIR}/scripts/lib/runtime_host_guard.sh" ]]; then
  # shellcheck source=scripts/lib/runtime_host_guard.sh
  source "${PROJECT_DIR}/scripts/lib/runtime_host_guard.sh"
  if runtime_host_is_cursor; then
    log "WARNING: starting from Cursor shell — experiment state will load, prefer Terminal.app for bot restart"
  fi
fi

"${PROJECT_DIR}/.venv/bin/python" <<'PY'
import json
import sys
sys.path.insert(0, ".")
from core.ops.forensic_experiment import start_experiment, summary

st = start_experiment(note="manual start via start_forensic_experiment.sh")
print(json.dumps(summary(st), indent=2))
PY

log "Experiment ACTIVE — 50 live closes target"
log "  Arm 1 (closes 1-25):  TREND ONLY — consensus_cont blocked"
log "  Arm 2 (closes 26-50): TREND + CONSENSUS — except consensus+volatile always blocked"
log "  MFE lock: peak >= 0.5% → aggressive profit lock (retrace 0.15%)"
log "Monitor: .venv/bin/python scripts/forensic_experiment_status.py"
log "Restart bot via LaunchAgent if not running so hooks are fresh."
