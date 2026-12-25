#!/usr/bin/env bash
# Pasang pemangkas log data sebagai macOS LaunchAgent (2026-08-22).
#
#   bash scripts/install_trim_data_logs_service.sh            # mingguan (Minggu 04:00)
#   TRIM_SCHEDULE=monthly bash scripts/install_trim_data_logs_service.sh
#   bash scripts/install_trim_data_logs_service.sh --uninstall
set -Eeuo pipefail
IFS=$'\n\t'

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LAUNCH_AGENTS="${HOME}/Library/LaunchAgents"
LABEL="com.jarvis.trimdatalogs"
UID_NUM="$(id -u)"
DOMAIN="gui/${UID_NUM}"
DST="${LAUNCH_AGENTS}/${LABEL}.plist"
SCHEDULE="${TRIM_SCHEDULE:-weekly}"

log() { printf '[%s] %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*"; }

if [[ "${1:-}" == "--uninstall" ]]; then
  launchctl bootout "${DOMAIN}/${LABEL}" >/dev/null 2>&1 || true
  rm -f "${DST}"
  log "dicopot: ${LABEL}"
  exit 0
fi

chmod +x "${PROJECT_DIR}/scripts/run_trim_data_logs.sh"
mkdir -p "${LAUNCH_AGENTS}" "${PROJECT_DIR}/logs"
cp "${PROJECT_DIR}/deploy/${LABEL}.plist" "${DST}"

# bulanan: ganti <key>Weekday</key><integer>0</integer> menjadi Day=1
if [[ "${SCHEDULE}" == "monthly" ]]; then
  /usr/libexec/PlistBuddy -c "Delete :StartCalendarInterval:Weekday" "${DST}" >/dev/null 2>&1 || true
  /usr/libexec/PlistBuddy -c "Add :StartCalendarInterval:Day integer 1" "${DST}" >/dev/null 2>&1 || true
  log "jadwal: BULANAN (tanggal 1, 04:00)"
else
  log "jadwal: MINGGUAN (Minggu, 04:00)"
fi

launchctl bootout "${DOMAIN}/${LABEL}" >/dev/null 2>&1 || true
launchctl bootstrap "${DOMAIN}" "${DST}"
log "terpasang: ${DST}"

if launchctl print "${DOMAIN}/${LABEL}" >/dev/null 2>&1; then
  log "aktif. cek jadwal: launchctl print ${DOMAIN}/${LABEL} | grep -A6 'run on'"
else
  log "PERINGATAN: LaunchAgent tidak terlihat setelah bootstrap"
fi

cat <<EOF

Perintah berguna:
  jalankan sekarang  : launchctl kickstart -k ${DOMAIN}/${LABEL}
  lihat hasil        : tail -40 ${PROJECT_DIR}/logs/trim_data_logs.log
  copot              : bash scripts/install_trim_data_logs_service.sh --uninstall
EOF
