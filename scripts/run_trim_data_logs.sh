#!/usr/bin/env bash
# Pembungkus pemangkas log untuk LaunchAgent (2026-08-22).
# Menambahkan stempel waktu + ringkasan ukuran ke logs/trim_data_logs.log,
# lalu memangkas log-nya sendiri supaya tidak ikut membengkak.
set -Eeuo pipefail
IFS=$'\n\t'

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOG="${PROJECT_DIR}/logs/trim_data_logs.log"
cd "${PROJECT_DIR}"

PY="${PROJECT_DIR}/.venv/bin/python3"
[[ -x "${PY}" ]] || PY="$(command -v python3)"

{
  echo "════════════════════════════════════════════════════════════"
  echo "[$(date '+%Y-%m-%d %H:%M:%S %z')] mulai pemangkasan"
  echo "sebelum: $(du -sh "${PROJECT_DIR}/data" 2>/dev/null | cut -f1)"
  "${PY}" "${PROJECT_DIR}/scripts/trim_data_logs.py" --apply 2>&1 || echo "!! gagal (rc=$?)"
  echo "sesudah: $(du -sh "${PROJECT_DIR}/data" 2>/dev/null | cut -f1)"
  echo "[$(date '+%Y-%m-%d %H:%M:%S %z')] selesai"
} >>"${LOG}" 2>&1

# jaga log ini tetap kecil (simpan 2000 baris terakhir)
if [[ -f "${LOG}" ]]; then
  tail -n 2000 "${LOG}" >"${LOG}.tmp" && mv "${LOG}.tmp" "${LOG}"
fi
