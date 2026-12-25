#!/bin/bash
# Pengaman live — periksa tiap 5 menit. Kalau ALERT, kirim ke stdout (cron akan lapor).
set +e
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO" || exit 0

LOG="$REPO/logs/pengaman_live.log"
# 19 Okt 2026: mode live (akun demo) -> periksa saldo & posisi bursa; peringatan dikirim ke Telegram
ARG=""
grep -q "^TRADING_MODE=live" "$REPO/.env" && ARG="--live"
OUT=$(.venv/bin/python3 scripts/hermes_pengaman_live.py $ARG 2>&1)

# simpan ringkas
{
  echo "=== $(date '+%Y-%m-%d %H:%M') ==="
  echo "$OUT" | grep -E "AKSI|ALERT|^  \[!\]|^  \[\?\]" | head -12
} >> "$LOG" 2>&1

# rotasi
if [ -f "$LOG" ]; then
  SZ=$(wc -l < "$LOG" 2>/dev/null || echo 0)
  if [ "$SZ" -gt 2000 ]; then
    tail -1000 "$LOG" > "$LOG.tmp" && mv "$LOG.tmp" "$LOG"
  fi
fi

# keluarkan HANYA kalau ada ALERT (supaya cron tenang)
if echo "$OUT" | grep -q "KIRIM_TELEGRAM"; then   # 20 Okt 2026: hanya bila alert berubah / pengingat 2 jam
  echo "### PENGAMAN LIVE — PERINGATAN ###"
  echo "$OUT" | tail -20
  printf '%s\n' "$OUT" | grep -E "^  \[!\]|AKSI" | .venv/bin/python3 -c "import sys; from core.ops.telegram_notifier import notify_critical; notify_critical('PENGAMAN LIVE (akun demo)\n' + sys.stdin.read()[:1500])" >/dev/null 2>&1
fi
exit 0
