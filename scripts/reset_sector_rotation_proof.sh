#!/usr/bin/env bash
# Reset sector rotation proof window to 0/N (independent from forensic audit epoch).
set -Eeuo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${PROJECT_DIR}"

PY="${PROJECT_DIR}/.venv/bin/python"
[[ -x "${PY}" ]] || PY=python3

NOTE="${1:-CLI reset — fresh sector rotation proof window}"

export SECTOR_PROOF_RESET_NOTE="${NOTE}"
"${PY}" - <<'PY'
import json
import os

from core.sector_rotation_proof import reset_sector_rotation_proof, sector_proof_progress

note = os.environ.get("SECTOR_PROOF_RESET_NOTE", "CLI reset")
reset_sector_rotation_proof(note=note)
p = sector_proof_progress()
snap_path = "data/ops/sector_rotation.json"
if os.path.isfile(snap_path):
    with open(snap_path, encoding="utf-8") as fh:
        snap = json.load(fh)
    if isinstance(snap, dict):
        snap.update(
            {
                "trade_count_epoch": p.get("trade_count_epoch"),
                "proof_epoch": p.get("epoch"),
                "proof_ready": p.get("proof_ready"),
                "proof_reset_note": p.get("reset_note"),
            }
        )
        tmp = snap_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(snap, fh, indent=2)
        os.replace(tmp, snap_path)
print(
    f"OK proof_epoch={p['epoch']} "
    f"progress={p['trade_count_epoch']}/{p['min_trades_for_proof']}"
)
PY
