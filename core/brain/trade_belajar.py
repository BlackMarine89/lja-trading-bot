"""Trade belajar (17 Okt 2026, permintaan Pemilik: "bot trading konsisten dan mengumpulkan data pembelajaran ... buruk di awal baik di akhir").

Masalah: entry tidak rutin (14 Okt 4, 15 Okt 10, 16 Okt 0, 17 Okt 2) dan jalur eksplorasi tidak pernah menghasilkan trade karena Ketua menolak.
Tanpa trade nyata yang rutin, bot tidak punya data eksekusi (slippage, perilaku exit, keputusan hold) untuk belajar.

Aturan: bila sudah BELAJAR_JEDA_JAM tanpa entry dan Ketua/mufakat tidak memilih apa pun, Python membuka SATU posisi kecil (BELAJAR_SIZE_PCT, bawaan 3%)
pada kandidat terbaik yang LOLOS semua pagar (gerbang biaya / eksplorasi, aturan belajar, tanpa veto penantang/risk/keuangan, skenario tidak melawan arah).
Maksimal BELAJAR_MAX_HARI per 24 jam; jeda otomatis 3 hari bila 10 trade belajar terakhir rata-rata rugi < BELAJAR_JEDA_RUGI_PCT.
Setiap trade belajar dicatat beserta fiturnya (data/brain/trade_belajar.jsonl) agar hasilnya dipakai aturan belajar & kurva belajar.
"""
from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path

log = logging.getLogger(__name__)
_REPO = Path(__file__).resolve().parents[2]
BERKAS = Path(os.environ.get("BELAJAR_BERKAS", str(_REPO / "data/brain/trade_belajar.jsonl")))


def _f(k: str, d: float) -> float:
    try:
        return float(os.environ.get(k, d) or d)
    except ValueError:
        return float(d)


def _mode_belajar() -> bool:
    """Paper, atau live di akun DEMO Bybit (19 Okt 2026, Pemilik: bot belajar live trading di akun demo). Live uang asli tetap mati."""
    m = os.environ.get("TRADING_MODE", "paper").strip().lower()
    demo = os.environ.get("BYBIT_DEMO", "0").strip().lower() in ("1", "true", "on", "yes")
    return m == "paper" or (m == "live" and demo and os.environ.get("LIVE_UANG_ASLI", "0").strip() != "1")


def aktif() -> bool:
    return os.environ.get("BELAJAR_MODE", "on").strip().lower() not in ("off", "0", "false") and _mode_belajar()


def _baca() -> list[dict]:
    try:
        return [json.loads(x) for x in BERKAS.read_text(encoding="utf-8").splitlines() if x.strip()]
    except (OSError, ValueError):
        return []


def hasil_bersama() -> list[dict]:
    """Catatan trade belajar sendiri + bot lain (ingatan bersama, 29 Okt 2026) — untuk BUKTI saja, bukan kuota/hitungan milik sendiri."""
    out = _baca()
    try:
        from core.brain import ingatan_bersama as _ib
        out += _ib.baris(BERKAS.name)
    except Exception:                                              # noqa: BLE001
        pass
    return out


def catat(rec: dict) -> None:
    try:
        BERKAS.parent.mkdir(parents=True, exist_ok=True)
        with BERKAS.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, default=str) + "\n")
    except OSError:
        pass


def entry_terakhir_ts(trades_path: Path | None = None, posisi: list[dict] | None = None) -> float:
    """Waktu entry terakhir (posisi terbuka atau trade tertutup)."""
    t = 0.0
    for p in posisi or []:
        t = max(t, float(p.get("opened_at") or 0))
        if p.get("hold_min") is not None:                          # konteks posisi LLM membawa umur (menit), bukan waktu buka
            t = max(t, time.time() - float(p.get("hold_min") or 0) * 60.0)
    try:
        pth = trades_path or (_REPO / "data/trades.jsonl")
        for ln in pth.read_text(encoding="utf-8").splitlines()[-50:]:
            try:
                t = max(t, float(json.loads(ln).get("opened_at") or 0))
            except (ValueError, TypeError):
                continue
    except OSError:
        pass
    return t


def boleh(sekarang: float | None = None, entry_terakhir: float = 0.0, n_aktif: int | None = None) -> tuple[bool, str]:
    """TRADING KONTINU (17 Okt 2026, arahan Pemilik): selama posisi aktif < BELAJAR_MIN_AKTIF (bawaan 3), trade belajar boleh tiap siklus
    (jeda waktu tidak berlaku) agar bot selalu punya posisi berjalan; di atas itu kembali ke aturan jeda BELAJAR_JEDA_JAM."""
    if not aktif():
        return False, "mati"
    now = sekarang or time.time()
    kurang = n_aktif is not None and n_aktif < int(_f("BELAJAR_MIN_AKTIF", 3))
    if not kurang and now - entry_terakhir < _f("BELAJAR_JEDA_JAM", 4.0) * 3600:
        return False, "masih ada entry baru-baru ini"
    if n_aktif is not None and n_aktif >= int(_f("BELAJAR_MAKS_AKTIF", 6)):
        return False, "posisi aktif sudah cukup banyak"
    R = _baca()
    if len([r for r in R if r.get("jenis") == "entry" and now - float(r.get("ts", 0)) < 86400]) >= int(_f("BELAJAR_MAX_HARI", 3)):
        return False, "kuota harian habis"
    hasil = [r for r in R if r.get("jenis") == "hasil"][-10:]
    if len(hasil) >= 10:
        rata = sum(float(r.get("pnl_pct") or 0) for r in hasil) / len(hasil)
        if rata < _f("BELAJAR_JEDA_RUGI_PCT", -2.5) and now - float(hasil[-1].get("ts", 0)) < 3 * 86400:
            return False, f"jeda 3 hari: 10 trade belajar terakhir rata {rata:.2f}%"
    return True, "ok"


def _skenario_terburuk(arah: str, sken: str) -> bool:
    """18 Okt 2026 (analisa exit): tolak skenario yang hasilnya jauh lebih buruk dari rata-rata semua skenario (bukti setup, bobot kebaruan).
    Relatif, bukan mutlak: simulasi bayangan belum memodelkan tangga/trailing sehingga semua skenario bernilai negatif; yang dibuang hanya yang
    tertinggal >= BELAJAR_BUKTI_MARGIN (0,5) poin persen dari rata-rata tertimbang (n_efektif >= 10)."""
    try:
        from core.brain import bukti_setup as _bs
        d = {k: v for k, v in _bs.hitung().items() if k.startswith("skenario|") and v.get("n_efektif", 0) >= 10}
        sw = sum(v["n_efektif"] for v in d.values())
        v = d.get(f"skenario|{arah}|{sken}")
        if not v or sw <= 0:
            return False
        rata = sum(x["rata"] * x["n_efektif"] for x in d.values()) / sw
        return v["rata"] <= rata - _f("BELAJAR_BUKTI_MARGIN", 0.5)
    except Exception:                                              # noqa: BLE001
        return False


def pilih(cand: list[dict], jury: dict, biaya: dict, veto, blok, keuangan: dict, sudah: set) -> dict | None:
    """Kandidat terbaik yang lolos semua pagar. Skenario tidak boleh menunjuk arah lawan."""
    from core.brain import skenario as _sk
    terbaik, skor_t = None, -1.0
    for s in cand:
        pr = str(s.get("pair"))
        arah = "short" if str(s.get("arah") or "").lower() == "short" else "long"
        b = biaya.get(pr) or {}
        _fin_enforce = os.environ.get("COST_FINANCE_MODE", "advisory").strip().lower() == "enforce"   # advisory: veto Keuangan hanya saran
        if pr in sudah or pr in veto or pr in blok or (_fin_enforce and (keuangan.get(pr) or {}).get("veto")) or not b.get("lolos"):
            continue
        sa = _sk.ARAH.get(str(s.get("skenario") or ""))
        if sa and sa != arah:
            continue
        pakai_condong = False
        if not sa and os.environ.get("BELAJAR_SKENARIO_CONDONG", "on").strip().lower() != "off":
            sa = _sk.ARAH.get(str(s.get("skenario_condong") or ""))   # 19 Okt 2026: skenario condong (bukti lebih lemah) boleh untuk belajar bila SEARAH
            if sa and sa != arah:
                continue
            pakai_condong = bool(sa)
        if os.environ.get("SKENARIO_MODE", "on").strip().lower() != "off" and not sa:
            continue                                               # 18 Okt 2026: skenario kosong/TIDAK_JELAS tidak dipakai belajar
        if _skenario_terburuk(arah, str(s.get("skenario") or "")):
            continue
        j = float(jury.get(pr) or 0)
        if j < _f("BELAJAR_MIN_JURY", 45.0):
            continue
        if pakai_condong and j < _f("BELAJAR_MIN_JURY_CONDONG", 45.0):
            continue                                               # bukti skenario sedang -> juri wajib lebih tinggi (SOL juri 34 lolos, 19 Okt)
        skor = j + (5.0 if sa == arah else 0.0)
        # 21 Okt 2026: bukti setup kini masuk skor juri (kualitas entry relatif) — tidak ditambahkan lagi agar tidak terhitung ganda
        if skor > skor_t:
            terbaik, skor_t = s, skor
    return terbaik


def label_skenario(s: dict) -> str:
    """Teks skenario yang BENAR-BENAR dipakai untuk alasan entry / Telegram (19 Okt 2026: dulu tertulis 'skenario TIDAK_JELAS' padahal
    entry memakai skenario condong yang searah -> terbaca seolah bot masuk tanpa arah)."""
    from core.brain import skenario as _sk
    sk = str(s.get("skenario") or "")
    skor = s.get("skenario_skor")
    if sk in _sk.ARAH:
        return f"skenario {sk} (bukti kuat{f', skor {skor}' if skor is not None else ''})"
    c = str(s.get("skenario_condong") or "")
    if c in _sk.ARAH:
        return f"skenario {c} (bukti sedang/condong{f', skor {skor}' if skor is not None else ''})"
    return "tanpa skenario"


def fitur(s: dict, b: dict, jury: float) -> dict:
    f = {k: s.get(k) for k in ("rsi", "vol_ratio", "atr_pct", "change_24h", "setup", "skenario", "skenario_condong", "bias_searah")}
    f.update({"net_rr": b.get("net_rr"), "sl_pct": b.get("sl_pct"), "target_pct": b.get("target_pct"), "gaya": b.get("gaya"),
              "eksplorasi": bool(b.get("eksplorasi")), "jury": jury, "arah": "short" if str(s.get("arah") or "").lower() == "short" else "long"})
    return f


def catat_hasil_belajar(pos) -> None:
    """Dipanggil saat posisi tertutup; hanya mencatat bila pair+waktu cocok dengan entry belajar yang terbuka."""
    try:
        pr = str(getattr(pos, "pair", ""))
        R = _baca()
        buka = [r for r in R if r.get("jenis") == "entry" and r.get("pair") == pr]
        if not buka:
            return
        e = buka[-1]
        if any(r.get("jenis") == "hasil" and r.get("entry_ts") == e.get("ts") for r in R):
            return
        if abs(float(getattr(pos, "opened_at", 0) or 0) - float(e.get("ts", 0))) > 3600:
            return
        catat({"ts": time.time(), "jenis": "hasil", "pair": pr, "entry_ts": e.get("ts"), "pnl": float(getattr(pos, "pnl", 0) or 0),
               "pnl_pct": float(getattr(pos, "pnl_pct", 0) or 0), "exit_reason": str(getattr(pos, "exit_reason", "") or ""), "fitur": e.get("fitur")})
    except Exception:                                              # noqa: BLE001
        log.debug("[BELAJAR] catat hasil gagal", exc_info=True)


# ───────────────────────── pola pemenang (eksploitasi) ─────────────────────────

def pilih_pola_pemenang(cand: list[dict], jury: dict, biaya: dict, veto, blok, keuangan: dict, sudah: set, n_aktif: int) -> tuple[dict, dict] | None:
    """POLA PEMENANG (18 Okt 2026, visi Pemilik: "melihat pola pemenang dan mengulanginya terus menerus").

    Kandidat yang setup-nya TERBUKTI MENANG (bukti_setup: skor >= POLA_MIN_SKOR, n >= POLA_MIN_N) dan lolos semua pagar dimasuki AKTIF —
    walau Ketua tidak memilih dan walau sudah ada posisi lain (sampai POLA_MAKS_AKTIF posisi total) — dengan ukuran lebih besar dari trade belajar.
    Pola terbukti kalah tidak pernah dipilih di sini. Hasilnya dicatat sebagai trade belajar (bobot ganda di bukti), sehingga pola yang berhenti
    menang otomatis kehilangan skornya (adaptif)."""
    if not aktif() or os.environ.get("POLA_MODE", "on").strip().lower() == "off":
        return None
    if n_aktif >= int(_f("POLA_MAKS_AKTIF", 8)):
        return None
    try:
        from core.brain import bukti_setup as _bs, skenario as _sk
    except Exception:                                              # noqa: BLE001
        return None
    _fin_enforce = os.environ.get("COST_FINANCE_MODE", "advisory").strip().lower() == "enforce"
    terbaik, skor_t = None, -1e9
    for s in cand:
        pr = str(s.get("pair"))
        arah = "short" if str(s.get("arah") or "").lower() == "short" else "long"
        b = biaya.get(pr) or {}
        if pr in sudah or pr in veto or pr in blok or (_fin_enforce and (keuangan.get(pr) or {}).get("veto")) or not b.get("lolos"):
            continue
        sa = _sk.ARAH.get(str(s.get("skenario") or ""))
        if sa and sa != arah:
            continue
        bk = _bs.untuk_kandidat(s, b.get("gaya"))
        if bk["skor"] < _f("POLA_MIN_SKOR", 0.3) or not any(v["n"] >= int(_f("POLA_MIN_N", 20)) for _, v in bk["cocok"]):
            continue
        if any(v["skor"] <= -0.5 for _, v in bk["cocok"]):          # satu sisi setup terbukti kalah -> bukan pola pemenang bersih
            continue
        j = float(jury.get(pr) or 0)
        if j < _f("POLA_MIN_JURY", 25.0):
            continue
        skor = bk["skor"] * 10 + j / 10
        if skor > skor_t:
            terbaik, skor_t = (s, bk), skor
    return terbaik
