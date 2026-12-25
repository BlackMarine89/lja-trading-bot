"""
PEREKAM TESIS — kumpulkan calon sinyal supply/demand NYATA (2026-09-22).

KENAPA MODUL INI ADA
════════════════════════════════════════════════════════════════════════
Marcus #3: "Fundamental menyajikan ketidakseimbangan SUPPLY dan DEMAND
sehingga akan terjadi pergerakan signifikan. Chart menunjukkan pergerakan
searah."

Upaya pertama memakai FUNDING RATE sebagai tesis. Diukur dari 1.016
keputusan nyata, dan hasilnya NEGATIF:

    nilai funding unik        : 19 dari 1.016 observasi
    di baseline bursa         : 84,8%  (+0,01% dan +0,005% persis)
    pair yang pernah negatif  : 4      (AAVE, APT, RENDER, HBAR)

Funding hanya informatif saat pasar tertekan. Di pasar tenang seluruh
universe duduk di angka default bursa — nol daya pisah. Gerbang berbasis
itu akan mengunci bot ke empat pair.

SUMBER YANG DIPAKAI SEKARANG: KETIDAKSEIMBANGAN ORDERBOOK
────────────────────────────────────────────────────────────────────────
`core/analysis/orderbook_analyzer.py` SUDAH menghitung imbalance_ratio
(volume bid / volume ask di 10 level teratas), dan bot SUDAH mengambil
orderbook tiap kandidat (~8 ms). Metriknya ada — tapi tidak pernah
direkam ke catatan trade, jadi tidak pernah bisa diuji.

Ini ketidakseimbangan supply-demand yang sesungguhnya: berapa banyak uang
antre membeli vs antre menjual, PADA SAAT ITU. Bukan turunan harga.

Itu penting karena ruang fitur turunan-harga sudah habis: banyak hipotesis
diuji dengan train/test + fee + FDR + lintas regime, nol lolos.

MODUL INI TIDAK MEMUTUSKAN APA PUN
────────────────────────────────────────────────────────────────────────
Ia hanya MEREKAM. Tidak ada gerbang, tidak ada veto, nol pengaruh ke
keputusan entry. Tujuannya membangun dataset yang bisa divonis
`hypothesis_mill` setelah beberapa ratus kandidat terkumpul.

Urutannya sengaja begitu: kami sudah dua kali memasang gerbang yang belum
pernah diuji (stochastic RSI<40 yang membungkam bot 29 jam, dan gerbang
tesis funding yang nol penolakan dari 1.016 keputusan). Kali ini ukur
dulu, baru putuskan.

DISIPLIN
 1. None != 0.0. Gagal ambil orderbook -> None, bukan nol.
 2. Tidak pernah melempar exception ke pemanggil.
 3. Dipanggil di jalur evaluasi kandidat; harus murah (orderbook sudah
    diambil bot, jadi ini cuma membaca metrik yang sudah dihitung).
 4. candidate_id sebagai kunci join ke entry_funnel_aborts & jurnal AI.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from typing import Any

import config

log = logging.getLogger(__name__)

_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_LOG_PATH = os.path.join(_REPO, "data", "analytics", "thesis_features.jsonl")
_LOCK = threading.Lock()


#
# ── CACHE + DEDUPE: dua masalah, satu obat ───────────────────────────
# Diukur dari 1.016 keputusan nyata (rentang 1,3 jam):
#
#     795 evaluasi kandidat per JAM, hanya 25 pair unik
#     91,3% adalah evaluasi ULANG pair yang sama dalam <60 detik
#
# Tanpa cache, perekam ini menambah ~795 panggilan REST orderbook per
# jam ke jalur entry yang panas — dan 91% di antaranya mubazir.
# `orderbook_analyzer` TIDAK punya cache sendiri (sudah diperiksa), jadi
# tiap panggilan benar-benar menembak bursa.
#
# Tapi bahaya yang LEBIH BESAR bukan rate limit, melainkan statistik:
# kalau 91% baris adalah duplikat, dataset akan terlihat n=1.016 padahal
# isinya cuma segelintir pengamatan independen. Itu pseudo-replikasi —
# n palsu yang membuat p-value terlihat meyakinkan tanpa alasan. Repo
# ini sudah pernah tertipu angka besar yang isinya sedikit (cluster
# 21->68 yang ternyata dikarang, funding 1.016 baris yang isinya 19
# nilai).
#
# Maka: satu pengamatan per pair per TTL. Yang dari cache TIDAK ditulis.
_TTL_S = 45.0
_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}


def enabled() -> bool:
    """Default NYALA — ini perekam, bukan gerbang. Risikonya hanya disk."""
    return bool(getattr(config, "THESIS_RECORDER_ENABLED", True))


def _num(v: Any) -> float | None:
    """None kalau tidak bisa jadi angka. JANGAN pernah mengarang 0.0."""
    try:
        if v is None:
            return None
        f = float(v)
        return f if f == f else None          # buang NaN
    except (TypeError, ValueError):
        return None


def collect(pair: str, *, depth: int = 10) -> dict[str, Any]:
    """
    Ambil metrik orderbook sebagai calon fitur tesis.

    Return dict; nilai None berarti TIDAK TAHU, bukan nol.
    """
    out: dict[str, Any] = {
        "ob_imbalance": None,        # bid_vol / ask_vol (>1 = tekanan beli)
        "ob_spread_pct": None,
        "ob_bid_depth": None,
        "ob_ask_depth": None,
        "ob_sell_wall": None,
        "ob_buy_support": None,
        "ob_valid": False,
    }
    try:
        from core.analysis.orderbook_analyzer import get_orderbook_metrics

        m = get_orderbook_metrics(pair, depth=depth)
        if not getattr(m, "valid", False):
            return out
        out.update({
            "ob_imbalance": _num(getattr(m, "imbalance_ratio", None)),
            "ob_spread_pct": _num(getattr(m, "spread_pct", None)),
            "ob_bid_depth": _num(getattr(m, "total_bid_volume", None)),
            "ob_ask_depth": _num(getattr(m, "total_ask_volume", None)),
            "ob_sell_wall": bool(getattr(m, "sell_wall_present", False)),
            "ob_buy_support": bool(getattr(m, "buy_support_present", False)),
            "ob_valid": True,
        })
    except Exception:
        log.debug("[THESIS_REC] ambil orderbook gagal pair=%s", pair, exc_info=True)
    return out


def record(
    pair: str,
    *,
    candidate_id: str = "",
    funding: float | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Rekam calon fitur tesis untuk satu kandidat.

    TIDAK memutuskan apa pun. Return dict fiturnya supaya pemanggil bisa
    menyisipkannya ke decision_trace kalau mau — tapi mengabaikannya juga
    tidak apa-apa.
    """
    if not enabled():
        return {}
    try:
        now = time.time()
        with _LOCK:
            hit = _CACHE.get(pair)
            segar = hit is not None and (now - hit[0]) < _TTL_S
        if segar:
            # Sudah diamati belum lama ini. Kembalikan nilainya supaya
            # pemanggil tetap dapat fitur, TAPI JANGAN tulis baris baru —
            # baris kedua bukan pengamatan kedua.
            return dict(hit[1])

        feat = collect(pair)
        with _LOCK:
            _CACHE[pair] = (now, dict(feat))

        if funding is None:
            # Ambil sendiri lewat cache bulk thesis_gate (TTL 600 s), supaya
            # kolom funding tetap ada di dataset MESKIPUN gerbang funding
            # sudah dimatikan. Murah, dan kalau gagal tetap None — bukan 0.0.
            try:
                from core.analysis.thesis_gate import funding_for

                funding = funding_for(pair)
            except Exception:
                funding = None
        rec = {
            "ts": round(time.time(), 3),
            "candidate_id": candidate_id or "",
            "pair": pair,
            "funding": funding,
            **feat,
        }
        if extra:
            for k, v in extra.items():
                if k not in rec:
                    rec[k] = v
        with _LOCK:
            os.makedirs(os.path.dirname(_LOG_PATH), exist_ok=True)
            with open(_LOG_PATH, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, default=str, ensure_ascii=False) + "\n")
        return feat
    except Exception:
        log.debug("[THESIS_REC] rekam gagal pair=%s", pair, exc_info=True)
        return {}


def snapshot(limit: int = 5000) -> dict[str, Any]:
    """
    Ringkasan daya pisah fitur yang terkumpul.

    Pertanyaan yang dijawab: apakah fitur ini punya VARIASI? Funding gagal
    di sini (19 nilai unik, 85% di baseline). Kalau orderbook juga datar,
    ia tidak akan bisa memisahkan apa pun dan tidak layak jadi gerbang.
    """
    import statistics

    try:
        if not os.path.isfile(_LOG_PATH):
            return {"rows": 0, "note": "belum ada data"}
        rows = []
        with open(_LOG_PATH, encoding="utf-8") as fh:
            for line in fh:
                try:
                    rows.append(json.loads(line))
                except Exception:
                    continue
        rows = rows[-limit:]
        v = [float(r["ob_imbalance"]) for r in rows
             if r.get("ob_imbalance") is not None]
        out: dict[str, Any] = {
            "rows": len(rows),
            "dengan_orderbook": len(v),
            "pair_unik": len({r.get("pair") for r in rows}),
        }
        if len(v) >= 20:
            q = statistics.quantiles(v, n=10)
            out.update({
                "imbalance_unik": len(set(round(x, 4) for x in v)),
                "imbalance_p10": round(q[0], 4),
                "imbalance_median": round(statistics.median(v), 4),
                "imbalance_p90": round(q[8], 4),
                "pct_tekanan_beli": round(sum(1 for x in v if x > 1.2) / len(v) * 100, 1),
                "pct_tekanan_jual": round(sum(1 for x in v if x < 0.8) / len(v) * 100, 1),
            })
        return out
    except Exception:
        return {"rows": 0, "note": "gagal baca"}
