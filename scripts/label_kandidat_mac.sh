#!/bin/bash
# PELABEL KANDIDAT — launcher Mac (dijalankan launchd tiap 60 menit).
# Kenapa ini WAJIB ada penjadwal: label kontrafaktual adalah satu-satunya
# sumber hasil bagi loop kalibrasi Hermes. Tanpa label, model menilai
# dirinya memakai cermin yang ia pegang sendiri (bias seleksi).
set +e
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOG="$REPO/logs/label_kandidat.log"
cd "$REPO" || exit 0

# rotasi log
if [ -f "$LOG" ]; then
  SZ=$(wc -l < "$LOG" 2>/dev/null || echo 0)
  if [ "$SZ" -gt 2000 ]; then
    tail -1000 "$LOG" > "$LOG.tmp" && mv "$LOG.tmp" "$LOG"
  fi
fi

{
  echo "=== $(date '+%Y-%m-%d %H:%M:%S') ==="
  .venv/bin/python3 scripts/label_kandidat.py --run 2>&1 | tail -8
} >> "$LOG" 2>&1

exit 0
