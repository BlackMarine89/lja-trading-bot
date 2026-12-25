"""
Portfolio Sizer — porsi modal per posisi ditentukan KETUA (LLM), dengan pagar Python.

Keputusan pemilik (7 Okt 2026): modal tidak harus dibagi rata ke 8 posisi. Ketua memilih `size_pct` per entry sesuai penilaiannya
(boleh lebih besar untuk peluang yang sangat baik). Tidak ada entry baru bila:
  1. modal terpakai >= batas penggunaan (default 90%) walau posisi < 8, atau
  2. sudah 8 posisi (slot penuh; modal dibagi sesuka Ketua sampai slot terakhir).

Pagar Python (selalu berlaku, tidak bisa dilewati LLM; semua dapat diubah lewat env):
  PORTFOLIO_USAGE_CAP   0.90  total modal terpakai (biaya perolehan posisi terbuka / ekuitas)
  SIZE_MIN_PCT          0.03  porsi minimum per posisi
  SIZE_MAX_PCT          0.20  porsi maksimum per posisi
  RISK_PER_TRADE_MAX_PCT 0.02 rugi maksimum per trade bila stop kena = ekuitas x 2% => size <= 2% / jarak_SL
  MAX_OPEN_POSITIONS    8
Ukuran akhir = jepit(pilihan Ketua, min..max) lalu dipotong oleh batas risiko per trade dan sisa kapasitas.
"""
from __future__ import annotations

import os

DEFAULT_SIZE_PCT = None          # bila Ketua tidak menyebut size_pct: bagi sisa kapasitas merata ke sisa slot


def _f(k: str, d: float) -> float:
    try:
        return float(os.environ.get(k, d) or d)
    except (TypeError, ValueError):
        return d


def kebijakan() -> dict:
    return {"cap": _f("PORTFOLIO_USAGE_CAP", 0.90), "min": _f("SIZE_MIN_PCT", 0.03), "max": _f("SIZE_MAX_PCT", 0.20),
            "risk": _f("RISK_PER_TRADE_MAX_PCT", 0.02), "max_pos": int(_f("MAX_OPEN_POSITIONS", 8))}


def normalisasi(v) -> float | None:
    """size_pct dari LLM -> pecahan (0-1). Menerima 0.12 atau 12 (persen). None bila tidak ada / tidak valid."""
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    if x <= 0:
        return None
    return x / 100.0 if x > 1.0 else x


def _biaya(p) -> float:
    try:
        if isinstance(p, dict):
            e, q = p.get("entry_price"), p.get("qty") or p.get("real_qty")
        else:
            e, q = getattr(p, "entry_price", 0), (getattr(p, "qty", 0) or getattr(p, "real_qty", 0))
        return float(e or 0) * float(q or 0)
    except (TypeError, ValueError):
        return 0.0


def keadaan(equity: float, positions: list, pol: dict | None = None) -> dict:
    pol = pol or kebijakan()
    eq = float(equity or 0)
    used = sum(_biaya(p) for p in positions or [])
    n = len(positions or [])
    used_pct = used / eq if eq > 0 else 0.0
    sisa = max(0.0, pol["cap"] - used_pct)
    slot = max(0, pol["max_pos"] - n)
    return {"equity": eq, "used": used, "used_pct": used_pct, "n_open": n, "slot_sisa": slot, "sisa_pct": sisa,
            "rata_per_slot": (sisa / slot if slot else 0.0), "penuh": (slot == 0 or used_pct >= pol["cap"]), "pol": pol,
            "alasan_penuh": ("slot penuh (%d/%d)" % (n, pol["max_pos"]) if slot == 0 else
                             ("modal terpakai %.0f%% >= batas %.0f%%" % (used_pct * 100, pol["cap"] * 100) if used_pct >= pol["cap"] else ""))}


def tentukan(size_llm, sl_pct: float, equity: float, positions: list, pol: dict | None = None) -> dict:
    """Ukuran akhir sebuah entry. sl_pct: jarak stop sebagai pecahan (0.08 = 8%).
    Mengembalikan {ok, size (pecahan ekuitas), alasan, status}. ok=False => entry ditolak (kapasitas)."""
    pol = pol or kebijakan()
    st = keadaan(equity, positions, pol)
    if st["penuh"]:
        return {"ok": False, "size": 0.0, "alasan": st["alasan_penuh"], "status": st}
    pilih = normalisasi(size_llm)
    asal = "Ketua"
    if pilih is None:
        pilih = st["rata_per_slot"]
        asal = "bagi rata sisa kapasitas"
    s = min(max(pilih, pol["min"]), pol["max"])
    cacatan = [f"{asal} {pilih * 100:.1f}%"]
    if s != pilih:
        cacatan.append(f"dijepit ke {s * 100:.1f}% (batas {pol['min'] * 100:.0f}–{pol['max'] * 100:.0f}%)")
    try:
        sl = float(sl_pct or 0)
    except (TypeError, ValueError):
        sl = 0.0
    if sl > 0 and pol["risk"] > 0:
        cap_risiko = pol["risk"] / sl
        if cap_risiko < s:
            s = cap_risiko
            cacatan.append(f"dipotong batas rugi per trade {pol['risk'] * 100:.1f}% (SL {sl * 100:.1f}%) -> {s * 100:.1f}%")
    if s > st["sisa_pct"]:
        s = st["sisa_pct"]
        cacatan.append(f"dipotong sisa kapasitas -> {s * 100:.1f}%")
    if s < pol["min"] - 1e-9:
        return {"ok": False, "size": 0.0, "alasan": f"sisa kapasitas {st['sisa_pct'] * 100:.1f}% < minimum {pol['min'] * 100:.0f}%", "status": st}
    return {"ok": True, "size": s, "alasan": "; ".join(cacatan), "status": st}


def blok_prompt(equity: float, positions: list) -> str:
    """Teks untuk Ketua: kapasitas modal dan aturan porsi."""
    pol = kebijakan()
    st = keadaan(equity, positions, pol)
    if st["penuh"]:
        return (f"\nKAPASITAS MODAL: {st['alasan_penuh']} — TIDAK ADA ENTRY BARU siklus ini (putuskan hanya exit/hold).\n")
    return ("\nKAPASITAS MODAL (kamu menentukan porsi tiap entry lewat size_pct, pecahan ekuitas, mis. 0.12 = 12%):\n"
            f"- ekuitas ${st['equity']:,.0f}; modal terpakai {st['used_pct'] * 100:.0f}% di {st['n_open']} posisi; sisa kapasitas {st['sisa_pct'] * 100:.0f}% "
            f"(batas total {pol['cap'] * 100:.0f}%); slot kosong {st['slot_sisa']} dari {pol['max_pos']}\n"
            f"- bila dibagi rata ke sisa slot: {st['rata_per_slot'] * 100:.1f}% per posisi. Kamu BOLEH memberi porsi lebih besar untuk peluang yang sangat kuat "
            "(jangan menghabiskan kapasitas bila masih ada pair bagus berikutnya) dan lebih kecil untuk yang kurang yakin.\n"
            f"- pagar Python: {pol['min'] * 100:.0f}–{pol['max'] * 100:.0f}% per posisi; rugi maksimum per trade {pol['risk'] * 100:.1f}% ekuitas "
            "(makin jauh stop, makin kecil porsi yang diizinkan); kelebihan dipotong otomatis. Sertakan size_pct dan alasan porsinya di setiap entry.\n")
