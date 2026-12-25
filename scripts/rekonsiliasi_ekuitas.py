#!/usr/bin/env python3
"""
REKONSILIASI EKUITAS — apakah uangnya benar-benar ada?

═══════════════════════════════════════════════════════════════════════
KENAPA
═══════════════════════════════════════════════════════════════════════
Tiga angka ini seharusnya sama, tapi bisa berbeda kalau ada bug kas:
ekuitas - modal, realized + unrealized, dan trading_pnl yang dilaporkan.
Jadi identitas ini harus bisa diperiksa kapan saja, bukan hanya saat ada
yang curiga.

═══════════════════════════════════════════════════════════════════════
IDENTITAS YANG DIUJI
═══════════════════════════════════════════════════════════════════════
  (1) ekuitas          == kas + nilai_pasar_posisi
  (2) kas              == modal + realized - modal_tertanam
  (3) unrealized       == nilai_pasar_posisi - modal_tertanam
  (4) ekuitas - modal  == realized + unrealized

modal_tertanam = SUM(qty * entry_price) + biaya masuk

Yang TIDAK dilakukan: menambal selisih, membulatkan, atau memilih definisi
yang kebetulan cocok. Kalau tidak rekonsiliasi, itu dilaporkan apa adanya.

CARA PAKAI:
  .venv/bin/python3 scripts/rekonsiliasi_ekuitas.py
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

RUNTIME = ROOT / "data" / "live" / "runtime_state.json"
RUNTIME_ALT = ROOT / "data" / "runtime_state.json"

# Toleransi. Harga bergerak antar-field dalam satu snapshot, jadi selisih
# kecil wajar. Di atas ini, ada yang salah secara struktural.
TOLERANSI = float(os.getenv("REKON_TOLERANSI", "1.0"))


def _rd(p):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except Exception:
        return None


def _f(v, d=0.0):
    try:
        x = float(v)
        return x if x == x else d
    except Exception:
        return d


def periksa(st: dict) -> dict:
    kas = _f(st.get("cash_quote"))
    kripto = _f(st.get("crypto_mtm_quote"))
    ekuitas = _f(st.get("equity_quote") or st.get("current_equity"))
    modal = _f(st.get("net_invested_capital") or st.get("starting_capital"), 10000.0)
    realized = _f(st.get("total_realized_pnl_quote"))
    unrealized = _f(st.get("total_unrealized_pnl_quote"))
    dilaporkan = _f(st.get("trading_pnl_quote"))

    pos = [p for p in (st.get("positions") or []) if isinstance(p, dict)]
    tertanam = 0.0
    pasar = 0.0
    for p in pos:
        qty = _f(p.get("qty"))
        entry = _f(p.get("entry") or p.get("entry_price"))
        last = _f(p.get("current_price") or p.get("last"))
        tertanam += qty * entry
        pasar += qty * last

    uji = [
        ("(1) ekuitas == kas + nilai pasar posisi",
         ekuitas, kas + kripto),
        ("(2) kripto_mtm == SUM(qty x harga)",
         kripto, pasar),
        ("(3) unrealized == nilai pasar - modal tertanam",
         unrealized, pasar - tertanam),
        ("(4) ekuitas - modal == realized + unrealized",
         ekuitas - modal, realized + unrealized),
        ("(5) kas == modal + realized - modal tertanam",
         kas, modal + realized - tertanam),
        ("(6) trading_pnl == realized + unrealized",
         dilaporkan, realized + unrealized),
    ]

    hasil = []
    for nama, kiri, kanan in uji:
        selisih = kiri - kanan
        hasil.append({
            "uji": nama, "kiri": round(kiri, 4), "kanan": round(kanan, 4),
            "selisih": round(selisih, 4), "lolos": abs(selisih) <= TOLERANSI,
        })

    return {
        "ekuitas": round(ekuitas, 4), "kas": round(kas, 4),
        "kripto": round(kripto, 4), "modal": round(modal, 2),
        "realized": round(realized, 4), "unrealized": round(unrealized, 4),
        "dilaporkan": round(dilaporkan, 4),
        "n_posisi": len(pos),
        "modal_tertanam": round(tertanam, 4),
        "nilai_pasar": round(pasar, 4),
        "uji": hasil,
    }


def main() -> int:
    st = _rd(RUNTIME) or _rd(RUNTIME_ALT)
    if not st:
        print("  runtime_state tidak terbaca.")
        return 1

    r = periksa(st)
    print("=" * 78)
    print("REKONSILIASI EKUITAS")
    print("=" * 78)
    print(f"  modal          : {r['modal']:>12,.2f}")
    print(f"  kas            : {r['kas']:>12,.2f}")
    print(f"  kripto (MTM)   : {r['kripto']:>12,.2f}")
    print(f"  ekuitas        : {r['ekuitas']:>12,.2f}")
    print(f"  posisi         : {r['n_posisi']} · tertanam "
          f"{r['modal_tertanam']:,.2f} · nilai pasar {r['nilai_pasar']:,.2f}")
    print(f"  realized       : {r['realized']:>12,.2f}")
    print(f"  unrealized     : {r['unrealized']:>12,.2f}")
    print(f"  trading_pnl    : {r['dilaporkan']:>12,.2f}")
    print()
    print(f"  {'identitas':<48}{'kiri':>11}{'kanan':>11}{'selisih':>11}")
    print("  " + "-" * 74)
    gagal = 0
    for u in r["uji"]:
        tanda = "OK " if u["lolos"] else "GAGAL"
        if not u["lolos"]:
            gagal += 1
        print(f"  {u['uji']:<48}{u['kiri']:>11,.2f}{u['kanan']:>11,.2f}"
              f"{u['selisih']:>10,.2f} {tanda}")

    print()
    if gagal:
        print(f"  {gagal} identitas TIDAK rekonsiliasi (toleransi {TOLERANSI}).")
        print("  Selisih ini TIDAK boleh ditambal. Setiap kesimpulan soal edge")
        print("  — ekspektasi per trade, skill, profit factor — dihitung dari")
        print("  angka-angka ini, jadi bukunya harus benar lebih dulu.")
    else:
        print("  Semua identitas rekonsiliasi.")
    return 1 if gagal else 0


if __name__ == "__main__":
    sys.exit(main())
