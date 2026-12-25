#!/usr/bin/env bash
# Stop forensic experiment — restore CONSENSUS_CONT and normal entry routing.
set -Eeuo pipefail
IFS=$'\n\t'

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${PROJECT_DIR}"

"${PROJECT_DIR}/.venv/bin/python" <<'PY'
import json
import sys

sys.path.insert(0, ".")
from core.ops.forensic_experiment import stop_experiment, summary

st = stop_experiment(note="manual stop via stop_forensic_experiment.sh")
print(json.dumps(summary(st), indent=2))
print("\nCONSENSUS block OFF — experiment inactive.")
PY
