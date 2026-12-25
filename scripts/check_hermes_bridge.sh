#!/usr/bin/env bash
# Pemeriksa jembatan Hermes — jalankan DI MAC (bukan di VPS).
#
#     ./scripts/check_hermes_bridge.sh
#
# Menjawab empat pertanyaan:
#   1. Tailscale hidup dan IP-nya berapa
#   2. Dashboard bind ke IP itu, atau diam-diam jatuh ke localhost
#   3. Permukaan Hermes menjawab dari alamat Tailscale
#   4. Endpoint lain TERTUTUP dari alamat Tailscale
#
# Poin 4 yang paling penting. Menguji lewat 127.0.0.1 akan selalu lolos
# sebagai localhost dan tidak membuktikan apa pun tentang akses dari VPS.

set -uo pipefail
cd "$(dirname "$0")/.." || exit 1

PORT="$(grep -E '^DASHBOARD_HTTP_PORT=' .env 2>/dev/null | cut -d= -f2 | tr -d ' ')"
PORT="${PORT:-8600}"
TOKEN="$(grep -E '^HERMES_API_TOKEN=' .env 2>/dev/null | cut -d= -f2- | tr -d ' ')"
BINDCFG="$(grep -E '^DASHBOARD_BIND_HOST=' .env 2>/dev/null | cut -d= -f2 | tr -d ' ')"

echo "======================================================================"
echo "  PEMERIKSA JEMBATAN HERMES"
echo "======================================================================"
echo "  DASHBOARD_BIND_HOST = ${BINDCFG:-(tidak diset -> localhost)}"
echo "  port                = $PORT"
echo "  token               = ${TOKEN:0:6}… (${#TOKEN} karakter)"
echo

# ── 1. Tailscale ──────────────────────────────────────────────────────────
TSIP=""
if command -v tailscale >/dev/null 2>&1; then
  TSIP="$(tailscale ip -4 2>/dev/null | head -1 | tr -d ' ')"
fi
if [ -n "$TSIP" ]; then
  echo "[1] Tailscale  : hidup, IP $TSIP"
else
  echo "[1] Tailscale  : TIDAK AKTIF / tidak terpasang"
  echo "                 -> dashboard akan gagal-tertutup ke 127.0.0.1"
  echo "                 -> Hermes tidak akan bisa menjangkau (ini disengaja)"
fi

# ── 2. Alamat yang benar-benar didengarkan ────────────────────────────────
echo
echo "[2] Port $PORT didengarkan di:"
LISTEN="$(lsof -nP -iTCP:"$PORT" -sTCP:LISTEN 2>/dev/null | awk 'NR>1{print $9}' | sort -u)"
if [ -z "$LISTEN" ]; then
  echo "     (tidak ada yang mendengarkan — dashboard mati?)"
else
  echo "$LISTEN" | sed 's/^/     /'
  case "$LISTEN" in
    *0.0.0.0*) echo "     !! 0.0.0.0 = TERBUKA KE SEMUA JARINGAN. Hentikan dan periksa." ;;
    *"$TSIP"*) echo "     OK: terikat ke alamat Tailscale" ;;
    *127.0.0.1*) echo "     Hanya localhost — Hermes belum bisa menjangkau." ;;
  esac
fi

# ── 3 & 4. Uji dari alamat Tailscale ──────────────────────────────────────
if [ -n "$TSIP" ] && [ -n "$TOKEN" ]; then
  echo
  echo "[3] Uji akses lewat $TSIP :"
  probe() {  # $1 = path, $2 = pakai token?, $3 = kode yang diharapkan
    local code
    if [ "$2" = "yes" ]; then
      code="$(curl -s -o /dev/null -w '%{http_code}' -m 8 \
              -H "X-Hermes-Token: $TOKEN" "http://$TSIP:$PORT$1")"
    else
      code="$(curl -s -o /dev/null -w '%{http_code}' -m 8 "http://$TSIP:$PORT$1")"
    fi
    if [ "$code" = "$3" ]; then
      printf "     OK    %-34s -> %s\n" "$1" "$code"
    else
      printf "     PERIKSA %-32s -> %s (harap %s)\n" "$1" "$code" "$3"
    fi
  }
  probe "/api/hermes/brief"        yes 200
  probe "/api/hermes/why_no_entry" yes 200
  probe "/api/hermes/brief"        no  403
  echo
  echo "[4] Endpoint lain harus TERTUTUP dari $TSIP :"
  probe "/api/cockpit"       yes 403
  probe "/api/trade_history" yes 403
  probe "/api/audit"         yes 403
  probe "/"                  yes 403
fi

echo
echo "======================================================================"
echo "Kalau [4] ada yang bukan 403, JANGAN biarkan jalan — beri tahu Jarvis."
echo "======================================================================"
