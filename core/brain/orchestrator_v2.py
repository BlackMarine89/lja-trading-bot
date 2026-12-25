from __future__ import annotations

"""
Orchestrator V2 — panel multi-model (17 cloud + 2 lokal), terintegrasi sebagai PEMUTUS UTAMA.

Rancangan 7 stage (roster dan peran dari rancangan pemilik, 6 Okt 2026), dengan perbaikan:
  * Data NYATA: analis menerima harga/RSI/volume/ATR/teknikal/riwayat pair dan posisi terbuka
    (dulu runner mengirim market_data kosong -> semua analis melihat "?" dan penantang memveto).
  * Veto PER PAIR (bukan global), dihitung di Python dari skor tiap penantang.
  * SL/TP dihitung Python SEBELUM risk review (dulu risk reviewer menilai SL yang belum ada).
  * Juri memberi skor per pair; Ketua memutus dengan ATURAN V1 yang sama (hold-duration, profit floor,
    profit-lock dst.) + ringkasan panel — bukan prompt baru tanpa aturan.
  * Auditor Python deterministik (pair harus dari kandidat yang dinilai panel, tidak diveto, slot ada,
    exit hanya untuk posisi yang ada) + auditor LLM lokal. Entry FAIL-CLOSED; exit/hold tidak pernah
    ditahan oleh kegagalan panel.
  * Berjalan di thread latar (orchestrator_worker) — tidak menahan loop trading.

Tahap:
  0 Python filter (sudah ada di orchestrator.filter_shortlist_pairs)
  1 Analis Pasar (6 model)      2 Analis Konteks (3)       P Panel Posisi (4; hanya bila ada posisi)
  3 Penantang / veto (3)        4 Risk Reviewer (2)        5 Juri (2)
  6 Ketua (1)                   7 Auditor + Pengawas lokal (2)
"""

import asyncio
import json
import logging
import math
import os
import re
import threading
import time
from typing import Any

from core.brain import filosofi as _fil
from core.brain import v2_live as live
from core.brain import v2_memory as mem
from core.risk import cost_gate as _cg
from core.risk import cost_profile as _cpf

log = logging.getLogger(__name__)

# ════════════════════════════════════════════════════════
# KONFIGURASI MODEL — 17 Cloud + 2 Local (roster pemilik)
# ════════════════════════════════════════════════════════

OLLAMA_CLOUD_URL = os.environ.get("OLLAMA_PRO_BASE_URL", "https://ollama.com")
try:
    from dotenv import load_dotenv
    load_dotenv()
except Exception:
    pass
try:                                                               # karyawan Python: pulihkan setelan yang pernah disetel Ketua
    from core.brain import v2_python as _vpy
    _vpy.terapkan_tersimpan()
except Exception:                                                  # noqa: BLE001
    pass
OLLAMA_API_KEY = os.environ.get("OLLAMA_PRO_API_KEY", "")
LOCAL_LLM_URL = os.environ.get("LOCAL_LLM_URL", "http://localhost:8789")

# Qwen Cloud (Token Plan) — 3rd fallback
QWEN_CLOUD_URL = os.environ.get("QWEN_CLOUD_URL", "").strip().rstrip("/")
QWEN_CLOUD_KEY = os.environ.get("QWEN_CLOUD_API_KEY", "").strip()
QWEN_CLOUD_MODEL = os.environ.get("QWEN_CLOUD_MODEL", "qwen3.8-max").strip()
_QWEN_MATI: dict = {}

_QWEN_TIM_KUOTA = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "data", "brain", "qwen_tim_kuota.json")


def _qwen_tim_hitung(tambah: int = 0) -> int:
    """Penghitung harian panggilan TIM lewat Qwen (terpisah dari Ketua)."""
    hari = time.strftime("%Y-%m-%d")
    try:
        d = json.load(open(_QWEN_TIM_KUOTA, encoding="utf-8"))
    except Exception:
        d = {}
    if d.get("hari") != hari:
        d = {"hari": hari, "panggilan": 0}
    if tambah:
        d["panggilan"] = int(d.get("panggilan", 0)) + tambah
        try:
            json.dump(d, open(_QWEN_TIM_KUOTA, "w", encoding="utf-8"))
        except Exception:
            pass
    return int(d.get("panggilan", 0))


def _qwen_siap() -> bool:
    """Qwen sebagai cadangan TIM (18 Okt 2026): kuota Token Plan Lite dibagi dengan Ketua, jadi DIBATASI —
    maks QWEN_TIM_MAKS_HARI panggilan/hari (bawaan 15), dan dimatikan bila Ketua Qwen sedang dijeda (kuota/izin)
    agar Ketua tetap kebagian credit. Lewat batas -> cadangan berikutnya (lokal)."""
    if not (QWEN_CLOUD_URL and QWEN_CLOUD_KEY) or _QWEN_MATI.get("t", 0) > time.time():
        return False
    if _qwen_tim_hitung() >= int(_envf("QWEN_TIM_MAKS_HARI", 15)):
        return False
    try:
        from core.brain import orchestrator as _o1
        if time.time() < float(_o1._qwen_kuota().get("jeda_sampai", 0) or 0):
            return False
    except Exception:
        pass
    return True

def _qwen_mati(alasan: str) -> None:
    if _QWEN_MATI.get("t", 0) <= time.time():
        log.warning("[ORCH_V2] Qwen Cloud bermasalah (%s) -> dilewati %d detik", alasan, int(_envf("ORCH_V2_QWEN_COOLDOWN_S", 300)))
    _QWEN_MATI["t"] = time.time() + _envf("ORCH_V2_QWEN_COOLDOWN_S", 300)

# Stage 1: Analis Pasar (6 model)
ANALIS_PASAR = [
    {"name": "deepseek-v4-pro:0813", "role": "tren_multi_tf", "desc": "Tren multi-timeframe (1d/4h/1h)"},
    {"name": "deepseek-v4.1-flash", "role": "momentum", "desc": "RSI, MACD, Stochastic — momentum"},
    {"name": "gemma4:31b", "role": "volume", "desc": "Volume relatif, order book depth, anomali"},
    {"name": "mistral-large-3:675b", "role": "volatilitas", "desc": "ATR historis vs real-time, Bollinger"},
    {"name": "gpt-oss:120b", "role": "order_book", "desc": "Bid/ask spread, depth imbalance, S/R"},
    {"name": "nemotron-3-ultra", "role": "btc_correlation", "desc": "BTC dominance, beta altcoin vs BTC"},
]

# Stage 2: Analis Konteks (3 model)
ANALIS_KONTEKS = [
    {"name": "glm-5.3", "role": "berita", "desc": "Berita, regulasi, hack, listing/delisting"},
    {"name": "kimi-k2.6", "role": "sentimen", "desc": "Fear & Greed, social sentiment, funding rate"},
    {"name": "kimi-k3", "role": "kalender_narasi", "desc": "Event calendar, narasi pasar (AI, DeFi, RWA)"},
]

# Stage 3: Penantang / Devil's Advocate (3 model)
PENANTANG = [
    {"name": "minimax-m3", "role": "fake_breakout", "desc": "Fake breakout, bull/bear trap, liquidation"},
    {"name": "kimi-k2.7-code", "role": "data_conflicts", "desc": "Kontradiksi antar indikator"},
    {"name": "gpt-oss:20b", "role": "liquidity_risk", "desc": "Slippage, spread, depth vs ukuran posisi"},
]

# Stage 4: Risk Reviewer (2 model)
RISK_REVIEWER = [
    {"name": "nemotron-3-super", "role": "scenario_loss", "desc": "Skenario rugi, max drawdown, recovery"},
    {"name": "glm-5.3-flash", "role": "sl_quality", "desc": "Kualitas SL, R:R, leverage risk"},
]

# Stage 5: Juri (2 model)
JURI = [
    {"name": "nemotron-3-nano:30b", "role": "compare_args", "desc": "Bandingkan argumen dari Stage 1-4"},
    {"name": "minimax-m2.7", "role": "score_decision", "desc": "Skor akhir 0-100 + confidence"},
    {"name": "mistral-large-4", "role": "validasi_silang", "desc": "Validasi silang skor beli (buy_score) dengan bukti angka; curigai skor tinggi tanpa dukungan data"},
]

# Stage 6: Ketua (1 model)
KETUA = {"name": "glm-5.2", "role": "final_decision", "desc": "Keputusan final + parameter"}
try:                                                               # 18 Okt 2026: Ketua utama = Qwen bila Token Plan aktif (nama ini tampil di kantor/dashboard)
    from core.brain import orchestrator as _o1k
    if _o1k._qwen_ketua_aktif():
        KETUA = {"name": os.environ.get("QWEN_CLOUD_MODEL", "qwen3.8-max"), "role": "final_decision", "desc": "Keputusan final + parameter (QwenCloud)"}
except Exception:                                                  # noqa: BLE001
    pass

# Stage 7: Lokal (2 model)
# 25 Okt 2026 (Pemilik: "auditor kalau bisa tidak menggunakan llm lokal ... lokal benar-benar cadangan terakhir"): model diatur lewat env.
# "nvidia:<id>" = NVIDIA NIM; nama tim cloud = jalur _call_cloud (Ollama -> VPS -> NVIDIA -> Gemini -> lokal); nama lokal lama = Ollama lokal.
_PEMERIKSA_LOKAL = ("qwen2.5-coder:3b", "qwen3:8b")
AUDITOR = {"name": os.environ.get("AUDITOR_MODEL", "qwen2.5-coder:3b").strip(), "role": "auditor", "desc": "Verifikasi vs data mentah"}
PENGAWAS = {"name": os.environ.get("PENGAWAS_MODEL", "qwen3:8b").strip(), "role": "pengawas", "desc": "Deteksi anomali perilaku model"}
for _pm in (AUDITOR, PENGAWAS):
    _pm["local"] = _pm["name"] in _PEMERIKSA_LOKAL

# Panel posisi (rancangan jalur EXIT/HOLD pemilik): 2 model cepat + 1 penantang + 1 risk
PANEL_POSISI_ANALIS = [ANALIS_PASAR[2], ANALIS_PASAR[1]]            # gemma4:31b, deepseek-v4.1-flash
PANEL_POSISI_PENANTANG = PENANTANG[2]                                # gpt-oss:20b
PANEL_POSISI_RISK = RISK_REVIEWER[1]                                 # glm-5.3-flash

# ── STRUKTUR v3.1 (11 Okt 2026): penugasan ulang karyawan YANG ADA (tanpa karyawan baru) ──────────────────
# Alasan (data 4 jam, 39.530 observasi): skor analis/juri/risk berkorelasi <=0 dengan hasil; 6 analis + 3 juri + 3 penantang + 2 risk
# mengerjakan hal yang sama; model lambat (kimi, minimax) menentukan lama siklus. Pemindahan:
#   Keuangan (baru): Direktur Keuangan + Komite Target (nilai realisme target), Bendahara (status kas/eksposur), Akuntan (pasca-trade).
#   Juri dihapus -> rubrik Python. Staf cadangan tetap dinilai bayangan tiap siklus entry ke-4. ORCH_V2_STRUKTUR=lama mengembalikan susunan lama.
STRUKTUR = os.environ.get("ORCH_V2_STRUKTUR", "v31").strip().lower()
_LAMA = {"ANALIS_PASAR": list(ANALIS_PASAR), "ANALIS_KONTEKS": list(ANALIS_KONTEKS), "PENANTANG": list(PENANTANG),
         "RISK_REVIEWER": list(RISK_REVIEWER), "JURI": list(JURI)}
KEUANGAN: list[dict] = []
BENDAHARA: dict | None = None
AKUNTAN: dict | None = None
CADANGAN: list[dict] = []
if STRUKTUR == "v31":
    def _pilih(daftar, nama, **ubah):
        for m in daftar:
            if m["name"] == nama:
                return dict(m, **ubah)
        return {"name": nama, **ubah}
    _a, _k, _p, _r, _j = ANALIS_PASAR, ANALIS_KONTEKS, PENANTANG, RISK_REVIEWER, JURI
    # 11 Okt 2026 (disetujui Pemilik): susunan analis mengikuti kartu skor (subset terbaik ds-v4-pro + nemo-ultra; semua subset tetap negatif -> dinilai ulang tiap kartu skor)
    ANALIS_PASAR = [_pilih(_a, "deepseek-v4-pro:0813", role="tren_momentum", desc="Tren 4H/1D, RSI, MACD, volume relatif — peluang beli tiap kandidat"),
                    _pilih(_a, "nemotron-3-ultra", role="struktur_resistance", desc="Struktur harga: resistance/support terdekat yang menjadi dasar target dan SL")]
    ANALIS_KONTEKS = [_pilih(_k, "glm-5.3", role="berita", desc="Berita, regulasi, sentimen, kalender dan narasi pasar")]
    PENANTANG = [_pilih(_p, "gpt-oss:20b", role="penantang", desc="Alasan KUAT membatalkan entry, berpatokan pada fakta Python")]
    RISK_REVIEWER = [_pilih(_r, "glm-5.3-flash", role="direktur_risiko", desc="Kualitas SL, R:R, kerugian skenario terburuk")]
    JURI = []                                                           # diganti rubrik Python (juri hanya menyalin analis; skill negatif)
    KEUANGAN = [{"name": "deepseek-v4-pro:0813", "role": "direktur_keuangan", "desc": "Direktur Keuangan: apakah target_pct REALISTIS tercapai dalam 1-7 hari (tren 4H, ADX, struktur, riwayat MFE); veto biaya bila ragu"},
                {"name": "mistral-large-4", "role": "komite_target", "desc": "Komite Target: pendapat kedua atas realisme target; target dari ATR dinilai lebih skeptis daripada dari resistance"}]
    BENDAHARA = {"name": "nemotron-3-super", "role": "bendahara", "desc": "Bendahara: status kas, eksposur, biaya, drawdown"}
    AKUNTAN = {"name": "deepseek-v4.1-flash", "role": "akuntan", "desc": "Akuntan pasca-trade: rincian biaya, gross vs net, satu pelajaran"}
    CADANGAN = [dict(m, cadangan=True) for m in (
        [x for x in _LAMA["ANALIS_PASAR"] if x["name"] in ("gemma4:31b", "gpt-oss:120b", "mistral-large-3:675b")] +
        [x for x in _LAMA["ANALIS_KONTEKS"] if x["name"] in ("kimi-k2.6", "kimi-k3")] +
        [x for x in _LAMA["PENANTANG"] if x["name"] in ("minimax-m3", "kimi-k2.7-code")] +
        [x for x in _LAMA["JURI"] if x["name"] in ("minimax-m2.7", "nemotron-3-nano:30b")])]
    LOKAL_ANALIS = {"name": os.environ.get("ORCH_V2_LOKAL_MODEL", "qwen3:8b").strip(), "role": "lokal_analis", "local": True, "timeout": 150, "cadangan": True,
                    "desc": "Analis lokal (bayangan): tren, momentum, struktur harga — peluang beli tiap kandidat"}
    CADANGAN = CADANGAN + [LOKAL_ANALIS]                              # tampil di roster cadangan; dinilai bayangan di kartu skor (tidak memengaruhi keputusan)
    # 19 Okt 2026: Gemini (tier gratis, kumpulan "bayangan") ikut dinilai bayangan tiap siklus bayangan; dipromosikan hanya bila kartu skor membuktikan
    GEMINI_ANALIS = {"name": "gemini-analis", "role": "tren_multi_tf", "gemini": True, "timeout": 45, "cadangan": True,
                     "desc": "Analis Gemini (bayangan, gratis): tren, momentum, struktur — peluang di ARAH kandidat"}
    if os.environ.get("GEMINI_API_KEY", "").strip() and os.environ.get("GEMINI_MODE", "on").strip().lower() != "off":
        CADANGAN = CADANGAN + [GEMINI_ANALIS]
    # 21 Okt 2026: NVIDIA NIM (kunci Pemilik, .env Mac) — analis bayangan seperti Gemini; dipromosikan hanya bila kartu skor membuktikan
    NVIDIA_ANALIS = {"name": "nvidia-analis", "role": "tren_multi_tf", "nvidia": True, "timeout": 60, "cadangan": True,
                     "desc": "Analis NVIDIA NIM (bayangan): tren, momentum, struktur — peluang di ARAH kandidat"}
    if os.environ.get("NVIDIA_API_KEY", "").strip() and os.environ.get("NVIDIA_MODE", "on").strip().lower() != "off":
        CADANGAN = CADANGAN + [NVIDIA_ANALIS]
    PANEL_POSISI_ANALIS = [_pilih(_a, "gemma4:31b", role="tren_momentum", desc="Tren 4H/1D, RSI, MACD, volume relatif — peluang beli tiap kandidat")]   # cepat (p50 2,6 dtk)
    PANEL_POSISI_PENANTANG = PENANTANG[0]                                # gpt-oss:20b
    PANEL_POSISI_RISK = None                                             # hold lebih ringan: 2 staf + Ketua

# ── Parameter (dapat diubah lewat env) ──────────────────
def _envf(k: str, d: float) -> float:
    try:
        return float(os.environ.get(k, d) or d)
    except ValueError:
        return float(d)


MODEL_TIMEOUT = int(_envf("ORCH_V2_TIMEOUT_S", 40))      # detik per panggilan model (bawaan)
# Terukur 6 Okt: model besar/lambat (kimi-k2.6/k3, nemotron-ultra/nano, minimax-m2.7, mistral-675b) butuh
# 5-14 dtk bahkan untuk balasan kecil; dengan prompt nyata batas 25 dtk menggagalkan 8 dari 21 model.
# 6 Okt 2026 (sore): kuorum+grace lama (4/6 + 8 dtk dst.) membatalkan model besar yang sebenarnya menjawab
# (minimax-m2.7 juri 3 dari 4 dibatalkan, nemotron-ultra 2 dari 4, glm-5.3 2 dari 4). Siklus entry hanya tiap 15
# menit, jadi waktu tambahan murah: beri semua model kesempatan menjawab (timeout & grace dinaikkan).
T_ANALIS, T_KONTEKS, T_PENANTANG, T_RISK, T_JURI, T_POSISI = (
    int(_envf("ORCH_V2_T_ANALIS", 60)), int(_envf("ORCH_V2_T_KONTEKS", 60)), int(_envf("ORCH_V2_T_PENANTANG", 45)),
    int(_envf("ORCH_V2_T_RISK", 45)), int(_envf("ORCH_V2_T_JURI", 60)), int(_envf("ORCH_V2_T_POSISI", 40)))
# grace (detik menunggu sisa model setelah kuorum tercapai)
G_ANALIS, G_KONTEKS, G_PENANTANG, G_RISK, G_JURI, G_POSISI = (
    _envf("ORCH_V2_G_ANALIS", 40), _envf("ORCH_V2_G_KONTEKS", 40), _envf("ORCH_V2_G_PENANTANG", 25),
    _envf("ORCH_V2_G_RISK", 35), _envf("ORCH_V2_G_JURI", 45), _envf("ORCH_V2_G_POSISI", 15))
CONCURRENCY = int(_envf("ORCH_V2_CONCURRENCY", 12))      # panggilan cloud bersamaan
MAX_CAND = int(_envf("ORCH_V2_MAX_CAND", 8))             # kandidat entry yang dinilai panel
MIN_RESPONDERS = 2                                       # responden minimum per stage entry
VETO_THRESHOLD = _envf("ORCH_V2_VETO_THRESHOLD", 0.85)   # cancel_score yang dihitung sebagai suara batal
RISK_BLOCK_SCORE = _envf("ORCH_V2_RISK_BLOCK", 0.8)      # risk_score yang dihitung sebagai suara blokir
MIN_JURY_BUY = _envf("ORCH_V2_MIN_JURY", 50.0)           # skor beli juri minimum (0-100)
MIN_CONFIDENCE = _envf("ORCH_V2_MIN_CONFIDENCE", 0.6)    # keyakinan Ketua minimum untuk entry
MAX_OPEN_POSITIONS = int(_envf("MAX_OPEN_POSITIONS", 8))

STAGE_KEYS = ["analis_pasar", "analis_konteks", "panel_posisi", "penantang", "risk_reviewer", "juri", "keuangan",
              "ketua", "auditor"]


# ════════════════════════════════════════════════════════
# INFRASTRUKTUR PANGGILAN LLM
# ════════════════════════════════════════════════════════

def _json_dari_teks(text: str) -> Any | None:
    """Ekstrak JSON dari balasan model (model berpikir sering menyisipkan teks/markdown)."""
    try:
        from core.brain.orchestrator import ekstrak_json
        r = ekstrak_json(text)
        if r is not None:
            return r
    except Exception:
        pass
    try:
        return json.loads(text)
    except Exception:
        pass
    s = text or ""
    if '"pairs"' in s:                       # daftar per pair (mungkin terpotong): ambil objek lengkapnya
        sv = _salvage_pairs(s)
        if sv:
            return sv
    # JSON seimbang terakhir dalam teks
    for start in range(len(s) - 1, -1, -1):
        if s[start] != "{":
            continue
        depth = 0
        for end in range(start, len(s)):
            c = s[end]
            depth += (c == "{") - (c == "}")
            if depth == 0:
                try:
                    return json.loads(s[start:end + 1])
                except Exception:
                    break
    return _salvage_pairs(s)


def _salvage_pairs(text: str) -> dict | None:
    """Balasan terpotong (token habis): ambil objek {"pair":...} yang LENGKAP satu per satu."""
    s = text or ""
    items, i = [], 0
    while True:
        k = s.find('"pair"', i)
        if k < 0:
            break
        a = s.rfind("{", 0, k)
        if a < 0:
            i = k + 6
            continue
        depth, end = 0, None
        for e in range(a, len(s)):
            depth += (s[e] == "{") - (s[e] == "}")
            if depth == 0:
                end = e
                break
        if end is None:
            break
        try:
            items.append(json.loads(s[a:end + 1]))
        except Exception:
            pass
        i = (end or k) + 1
    return {"pairs": items} if items else None


def _num(x: Any, default: float | None = None) -> float | None:
    """float aman: None/teks aneh -> default (dulu float(None) menjatuhkan seluruh siklus)."""
    try:
        v = float(x)
        return v if math.isfinite(v) else default
    except (TypeError, ValueError):
        return default


_OLLAMA_LOKAL_MATI: dict = {}


_CLOUD_MATI: dict = {}


def _jeda_ollama_sampai() -> float:
    """22 Okt 2026 (Pemilik: kuota Ollama Pro baru reset November; pakai LLM terbaik yang masih aktif): OLLAMA_JEDA_SAMPAI=YYYY-MM-DD
    menganggap Ollama cloud dijeda sampai tanggal itu (00:00 waktu lokal) -> tim langsung lewat VPS/NVIDIA tanpa mencoba lalu ditolak 429."""
    v = os.environ.get("OLLAMA_JEDA_SAMPAI", "").strip()
    if not v:
        return 0.0
    try:
        return time.mktime(time.strptime(v[:10], "%Y-%m-%d"))
    except ValueError:
        return 0.0


if _jeda_ollama_sampai() > time.time():
    _CLOUD_MATI["t"] = _jeda_ollama_sampai()
_SIKLUS_ENTRY = 0                                  # penghitung siklus entry (staf cadangan dinilai bayangan tiap ke-4)
import contextvars as _cv
_WAJIB_PAIRS: "_cv.ContextVar[list]" = _cv.ContextVar("wajib_pairs", default=[])


_FAKTA: "_cv.ContextVar[dict]" = _cv.ContextVar("fakta_pair", default={})


def _fakta_pair(s: dict, risk: dict) -> dict:
    """Fakta terhitung (Python) per kandidat: alasan batal vs pendukung dari angka & teks teknikal. Dipakai penantang/juri mode lokal
    agar opini mereka berbeda dari analis dan berpijak pada data (bukan menyalin skor atau menjawab 0.5 serba netral)."""
    pair = str(s.get("pair", ""))
    tech = (_teknikal(pair) or "").lower()
    rsi, vr, chg = _num(s.get("rsi")), _num(s.get("vol_ratio")), _num(s.get("change_24h"))
    ps = (risk.get("pair_scores") or {}).get(pair, {})
    wr, n = _num(ps.get("wr")), _num(ps.get("n", ps.get("trades")), 0) or 0
    batal, dukung = [], []
    sk, arah_c = s.get("skenario"), ("short" if str(s.get("arah") or "").lower() == "short" else "long")
    # SADAR ARAH (19 Okt 2026): dulu sinyal turun selalu 'batal' & sinyal naik selalu 'pendukung', juga untuk kandidat SHORT -> short bagus (tren turun
    # kuat) dinilai buruk oleh penantang/juri dan short melawan tren naik dinilai baik. Sinyal naik/turun kini dipetakan sesuai arah kandidat.
    turun, naik = [], []
    if "downtrend" in tech: turun.append("EMA/tren turun")
    if "adx bearish" in tech: turun.append("ADX bearish")
    if "reversing down" in tech or "macd bearish" in tech: turun.append("MACD melemah")
    if "uptrend" in tech and "downtrend" not in tech: naik.append("EMA/tren naik")
    if "macd bullish" in tech and "reversing down" not in tech: naik.append("MACD naik")
    if "adx bullish" in tech: naik.append("ADX bullish")
    searah, lawan = (turun, naik) if arah_c == "short" else (naik, turun)
    dukung += searah
    batal += lawan
    if vr is not None and vr < 0.8: batal.append(f"volume lemah {vr:.1f}x")
    if chg is not None and (chg < -4 if arah_c == "long" else chg > 4): batal.append(f"{'turun' if chg < 0 else 'naik'} {chg:+.1f}% 24j melawan arah")
    if wr is not None and n >= 5 and wr < 40: batal.append(f"riwayat buruk {wr:.0f}%({n:.0f})")
    if vr is not None and vr >= 1.3: dukung.append(f"volume ramai {vr:.1f}x")
    # RSI BUKAN penentu (RSI tinggi bisa lanjut naik atau berbalik; RSI rendah bisa memantul atau jatuh terus): bukti skenario yang menentukan.
    if sk:
        try:
            from core.brain import skenario as _skn
            sarah = _skn.ARAH.get(sk)
            if sarah == arah_c:
                dukung.append(f"skenario {sk}: " + ", ".join((s.get("skenario_teks") or "").split("bukti=[")[-1].split("]")[0].split("; ")[:4]))
            elif sarah:
                batal.append(f"skenario {sk} menunjuk arah LAWAN")
            else:
                batal.append("skenario tidak jelas (bukti campur)")
        except Exception:                                          # noqa: BLE001
            pass
    elif rsi is not None and 30 <= rsi <= 60:
        dukung.append(f"RSI netral {rsi:.0f}")
    if chg is not None and (chg > 0 if arah_c == "long" else chg < 0): dukung.append(f"{'naik' if chg > 0 else 'turun'} {chg:+.1f}% 24j searah")
    if wr is not None and n >= 5 and wr >= 55: dukung.append(f"riwayat baik {wr:.0f}%({n:.0f})")
    return {"pair": pair, "batal": batal, "dukung": dukung}


def _teks_fakta(f: dict) -> str:
    return "\n".join(f"- {v['pair']}: alasan_batal={len(v['batal'])} [{'; '.join(v['batal']) or '-'}] | pendukung={len(v['dukung'])} [{'; '.join(v['dukung']) or '-'}]"
                      for v in f.values())


def _akhiran_stage(stage: str) -> str:
    f = _FAKTA.get()
    if not f:
        return ""
    if stage == "penantang":
        return ("\n\nFAKTA TERHITUNG (Python, per pair):\n" + _teks_fakta(f) +
                "\nATURAN SKOR (model lokal): cancel_score berpatokan pada jumlah alasan_batal: 0->0.15, 1->0.30, 2->0.45, 3->0.60, 4->0.75, 5 atau lebih->0.90; "
                "boleh disesuaikan maksimal +-0.15 dengan alasan ANGKA dari data. DILARANG memberi 0.5 untuk semua pair: bedakan antar pair dan sebut alasan batal yang dipakai.")
    if stage == "juri":
        return ("\n\nFAKTA TERHITUNG (Python, per pair):\n" + _teks_fakta(f) +
                "\nRUBRIK JURI (hitung SENDIRI, jangan menyalin skor analis): kesegaran setup / TIDAK mengejar gerak 24j yang sudah jauh 0-25, bukti SKENARIO searah arah (bukti dikurangi kontra) 0-25, konteks tren 4H 0-15, volume 0-15, riwayat/risk 0-20; "
                "buy_score = jumlah poin. Pair dengan alasan_batal banyak dan pendukung sedikit harus bernilai rendah, dan sebaliknya. Tulis di key_factors poin rubrik yang terpenuhi.")
    return ""


def _akhiran_wajib() -> str:
    """Model lokal 8B sering menjawab satu pair rekaan ('BTC/USDT 0.5, data tidak ada') bila prompt panjang. Daftar wajib + larangan
    pair di luar daftar membuat tiap kandidat benar-benar dinilai (9 Okt 2026: semua skor analis kosong, jury kosong, tidak ada entry)."""
    ps = _WAJIB_PAIRS.get()
    if not ps:
        return ""
    return ("\n\nWAJIB (model lokal): keluarkan TEPAT satu entri di \"pairs\" untuk SETIAP pair berikut, nama persis seperti tertulis, "
            "dan JANGAN menambah pair lain (mis. BTC/USDT) di luar daftar: " + ", ".join(ps) + ". Nilai tiap pair dari data teknikal yang ADA "
            "(RSI, EMA, MACD, ADX, volume, ATR, setup); skor netral 0.5 hanya bila benar-benar tidak ada data apa pun untuk pair itu.")


_VPS_MATI: dict = {}
# Sumber kedua (VPS Hermes, OpenAI-kompatibel): hanya model cbcn/* yang terbukti membalas JSON bersih (diuji 9 Okt 2026).
# Model roster -> model VPS terdekat. Selain tabel ini -> cbcn/deepseek-v4-flash.
_VPS_MAP = {   # 22 Okt 2026 (Pemilik: "update ke model lebih baru & stabil"; uji 3x prompt analis: semua 3/3): kimi-k2.7 (26 dtk) -> kimi-k3-1 (8,7 dtk),
    # deepseek-v4-flash -> deepseek-v4.1-flash (3,2 dtk), glm-5.3-flash kini tersedia sendiri. Ollama Pro 429 sepanjang hari -> peta ini = otak tim sebenarnya.
    "glm-5.2": "cbcn/glm-5.2", "glm-5.3": "cbcn/glm-5.3", "glm-5.3-flash": "cbcn/glm-5.3-flash",
    "kimi-k2.6": "cbcn/kimi-k3-1", "kimi-k3": "cbcn/kimi-k3-1", "kimi-k2.7-code": "cbcn/kimi-k3-1", "minimax-m3": "cbcn/kimi-k3-1",
    "minimax-m2.7": "cbcn/glm-5.3", "nemotron-3-super": "cbcn/glm-5.3",
    "deepseek-v4-pro:0813": "cbcn/deepseek-v4-pro", "gpt-oss:120b": "cbcn/deepseek-v4-pro", "mistral-large-3:675b": "cbcn/deepseek-v4-pro",
    "mistral-large-4": "cbcn/deepseek-v4-pro", "nemotron-3-ultra": "cbcn/deepseek-v4-pro",
    "deepseek-v4.1-flash": "cbcn/deepseek-v4.1-flash", "gemma4:31b": "cbcn/deepseek-v4.1-flash", "gpt-oss:20b": "cbcn/deepseek-v4.1-flash",
    "nemotron-3-nano:30b": "cbcn/deepseek-v4.1-flash",
}


def _vps_cfg() -> tuple[str, str]:
    return os.environ.get("VPS_LLM_URL", "").strip().rstrip("/"), os.environ.get("VPS_LLM_API_KEY", "").strip()


def _vps_siap() -> bool:
    u, k = _vps_cfg()
    return os.environ.get("ORCH_V2_VPS", "1").strip().lower() not in ("0", "false", "off", "no") and bool(u and k) and _VPS_MATI.get("t", 0) <= time.time()


def _vps_aktif() -> bool:
    """Ollama Pro tertahan (429) tetapi VPS siap: panel penuh dipanggil lewat VPS (cepat, paralel) — bukan model lokal."""
    return (os.environ.get("ORCH_V2_LOKAL", "0").strip().lower() == "auto" and _CLOUD_MATI.get("t", 0) > time.time() and _vps_siap())


def _vps_mati(alasan: str) -> None:
    if _VPS_MATI.get("t", 0) <= time.time():
        log.warning("[ORCH_V2] VPS bermasalah (%s) -> dilewati %d detik, pakai LLM lokal", alasan, int(_envf("ORCH_V2_VPS_COOLDOWN_S", 300)))
    _VPS_MATI["t"] = time.time() + _envf("ORCH_V2_VPS_COOLDOWN_S", 300)


def _lokal() -> bool:
    """Mode LLM lokal (9 Okt 2026: kuota Ollama Pro habis, 429).
    ORCH_V2_LOKAL=1 -> selalu lokal; =auto (disarankan) -> cloud dulu, begitu kuota habis (429/401/402/403) cloud dilewati
    ORCH_V2_CLOUD_COOLDOWN_S detik (bawaan 900) dan semua panggilan memakai model lokal, lalu otomatis mencoba cloud lagi; =0 -> cloud saja."""
    m = os.environ.get("ORCH_V2_LOKAL", "0").strip().lower()
    if m in ("1", "true", "on", "yes"):
        return True
    return m == "auto" and _CLOUD_MATI.get("t", 0) > time.time() and not _vps_siap()


def _cloud_mati(status) -> None:
    if os.environ.get("ORCH_V2_LOKAL", "0").strip().lower() == "auto" and status in (429, 401, 402, 403):
        if _CLOUD_MATI.get("t", 0) <= time.time():
            log.warning("[ORCH_V2] cloud HTTP %s (kuota/izin) -> pakai %s %d detik", status, "VPS Hermes" if _vps_siap() else "LLM lokal", int(_envf("ORCH_V2_CLOUD_COOLDOWN_S", 900)))
        _CLOUD_MATI["t"] = max(time.time() + _envf("ORCH_V2_CLOUD_COOLDOWN_S", 900), _jeda_ollama_sampai())


async def _call_lokal_penuh(session, model: str, prompt: str, system: str, timeout: float) -> dict:
    """Satu model lokal (llm_server, Qwen2.5-7B) menggantikan model cloud mana pun. Nama model asli dipertahankan di hasil
    supaya peran/statistik tim tetap terbaca; server lokal mengantre permintaan, jadi batas waktu dibuat longgar."""
    import aiohttp
    big = model == KETUA["name"] or model.startswith("glm-5.2")
    msgs = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
    lm = os.environ.get("ORCH_V2_LOKAL_MODEL", "qwen3:8b").strip()
    try:
        from core.brain import llm_lucky as _lk
        if _lk.siap() and not _lk.terlalu_panjang(prompt, system):                # PC Lucky lebih dulu; gagal -> jalur Mac di bawah
            _r = await _lk.chat(session, msgs, int(_envf("ORCH_V2_LOKAL_TOK_KETUA", 1800)) if big else int(_envf("ORCH_V2_LOKAL_TOK", 800)), max(timeout, 120.0 if big else 60.0), besar=big)
            if _r is not None:
                _r["model"] = model
                return _r
    except Exception:                                                           # noqa: BLE001
        log.debug("[LUCKY] jalur Lucky gagal (pakai Mac)", exc_info=True)
    if lm and not _OLLAMA_LOKAL_MATI.get("t", 0) > time.time():                 # utama: Ollama (Metal, keep_alive, antrean sendiri); gagal -> llm_server 7B
        t0 = time.time()
        try:
            pl = {"model": lm, "messages": msgs, "stream": False, "think": False, "keep_alive": os.environ.get("ORCH_V2_LOKAL_KEEPALIVE", "30m"),
                  "options": {"num_ctx": int(_envf("ORCH_V2_LOKAL_CTX", 12288)), "temperature": 0.2,
                              "num_predict": int(_envf("ORCH_V2_LOKAL_TOK_KETUA", 1800)) if big else int(_envf("ORCH_V2_LOKAL_TOK", 800))}}
            from core.brain import llm_gate as _gate
            async with _gate.giliran_async(), session.post(f"{OLLAMA_LOCAL_URL}/api/chat", json=pl, timeout=aiohttp.ClientTimeout(total=max(timeout, _envf("ORCH_V2_LOKAL_T", 420)))) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    content = (data.get("message") or {}).get("content", "") or ""
                    content = re.sub(r"<think>.*?</think>", "", content, flags=re.S).strip()
                    return {"model": model, "ok": bool(content), "response": content, "via": "ollama:" + lm,
                            "error": "" if content else "kosong", "latency_ms": int((time.time() - t0) * 1000)}
                if resp.status == 404:                                           # model belum diunduh: jangan coba lagi selama 5 menit
                    _OLLAMA_LOKAL_MATI["t"] = time.time() + 300
        except asyncio.TimeoutError:
            return {"model": model, "ok": False, "error": "timeout lokal", "latency_ms": int((time.time() - t0) * 1000)}
        except Exception:                                                        # noqa: BLE001
            _OLLAMA_LOKAL_MATI["t"] = time.time() + 60
    payload = {"model": "lokal", "messages": msgs, "max_tokens": int(_envf("ORCH_V2_LOKAL_TOK_KETUA", 1500)) if big else int(_envf("ORCH_V2_LOKAL_TOK", 700)),
               "temperature": 0.2}
    t0 = time.time()
    try:
        async with session.post(f"{LOCAL_LLM_URL}/v1/chat/completions", json=payload,
                                timeout=aiohttp.ClientTimeout(total=max(timeout, _envf("ORCH_V2_LOKAL_T", 420)))) as resp:
            data = await resp.json()
            content = (((data.get("choices") or [{}])[0]).get("message") or {}).get("content", "") or ""
            return {"model": model, "ok": bool(content.strip()), "response": content, "via": "lokal",
                    "error": "" if content.strip() else ("kosong" if resp.status == 200 else f"HTTP {resp.status}"),
                    "latency_ms": int((time.time() - t0) * 1000)}
    except asyncio.TimeoutError:
        return {"model": model, "ok": False, "error": "timeout lokal", "latency_ms": int((time.time() - t0) * 1000)}
    except Exception as e:                                      # noqa: BLE001
        return {"model": model, "ok": False, "error": type(e).__name__ + ": " + str(e)[:60], "latency_ms": int((time.time() - t0) * 1000)}


async def _call_gemini(session, model: str, prompt: str, system: str, timeout: float) -> dict | None:
    """Gemini tier gratis (kumpulan Flash-Lite/Gemma, rotasi kuota) sebagai cadangan anggota tim. None bila tidak tersedia/habis."""
    try:
        from core.brain import gemini_cadangan as _gem
        if not _gem.aktif():
            return None
        t0 = time.time()
        teks, gm = await _gem.panggil_async(session, prompt, system, "tim", min(max(timeout, 20), 60))
        if teks:
            return {"model": model, "ok": True, "response": teks, "via": "gemini:" + gm, "error": "", "latency_ms": int((time.time() - t0) * 1000)}
    except Exception:                                                  # noqa: BLE001
        log.debug("[ORCH_FALLBACK] gemini gagal", exc_info=True)
    return None


async def _call_gemini_atau_lokal(session, model: str, prompt: str, system: str, timeout: float) -> dict:
    """19 Okt 2026: sebelum turun ke model lokal kecil, coba Gemini gratis (lebih kuat & cepat)."""
    g = await _call_gemini(session, model, prompt, system, timeout)
    if g:
        log.info("[ORCH_FALLBACK] model=%s -> GEMINI (%s)", model, g["via"])
        return g
    m = await _call_mimo(model, prompt, system, timeout)            # 1 Nov 2026: MiMo sebelum model lokal (lokal = cadangan terakhir)
    if m:
        log.info("[ORCH_FALLBACK] model=%s -> MIMO (%s)", model, m["via"])
        return m
    return await _call_lokal_penuh(session, model, prompt, system, timeout)


async def _call_mimo(model: str, prompt: str, system: str, timeout: float, model_id: str | None = None) -> dict | None:
    """Xiaomi MiMo (core/brain/mimo.py). None bila tidak aktif / kena batas / gagal."""
    try:
        from core.brain import mimo as _mm
        if not _mm.aktif():
            return None
        t0 = time.time()
        mid = model_id or _mm.model()
        teks = await _mm.panggil_async(prompt, system, min(max(timeout, 20), 90), mid)
        if teks:
            return {"model": model, "ok": True, "response": teks, "via": "mimo:" + mid, "error": "", "latency_ms": int((time.time() - t0) * 1000)}
    except Exception:                                                  # noqa: BLE001
        log.debug("[ORCH_FALLBACK] mimo gagal", exc_info=True)
    return None


async def _call_vps(session, model: str, prompt: str, system: str, timeout: float) -> dict:
    """Sumber kedua: VPS Hermes (OpenAI-kompatibel, model cbcn/*). Gagal -> VPS dilewati sementara dan panggilan jatuh ke model lokal."""
    import aiohttp
    url, key = _vps_cfg()
    log.info("[VPS_CALL] model=%s url=%s key_set=%s", model, url, bool(key))
    vm = _VPS_MAP.get(model, "cbcn/deepseek-v4.1-flash")
    big = model == KETUA["name"] or model.startswith("glm-5.2")
    msgs = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
    mt = 3000 if big else (4000 if model == "glm-5.3" else 1600)
    t0 = time.time()
    # balasan kosong sesekali (terukur 9 Okt: kimi-k2.7 kosong pada 3 dari 14 panggilan paralel): ulangi sekali, lalu model cadangan VPS (deepseek-v4-flash)
    for vm_i in dict.fromkeys([vm, vm, "cbcn/deepseek-v4.1-flash"]):
        payload = {"model": vm_i, "messages": msgs, "temperature": 0.2, "max_tokens": mt}
        try:
            async with session.post(f"{url}/chat/completions", json=payload, headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                                    timeout=aiohttp.ClientTimeout(total=min(max(timeout, 20), 120))) as resp:
                if resp.status != 200:
                    _vps_mati(f"HTTP {resp.status}")
                    return await _call_nvidia_sama(session, model, prompt, system, timeout) or await _call_gemini_atau_lokal(session, model, prompt, system, timeout)
                data = await resp.json()
                content = (((data.get("choices") or [{}])[0]).get("message") or {}).get("content", "") or ""
                if content.strip():
                    return {"model": model, "ok": True, "response": content, "via": "vps:" + vm_i, "error": "", "latency_ms": int((time.time() - t0) * 1000)}
        except Exception as e:                                                 # noqa: BLE001
            _vps_mati(type(e).__name__)
            return await _call_nvidia_sama(session, model, prompt, system, timeout) or await _call_gemini_atau_lokal(session, model, prompt, system, timeout)
    return {"model": model, "ok": False, "error": "kosong (vps)", "via": "vps:" + vm, "latency_ms": int((time.time() - t0) * 1000)}


async def _call_qwen(session, model: str, prompt: str, system: str, timeout: float) -> dict:
    """Qwen Cloud (Token Plan) — OpenAI-compatible, 3rd fallback."""
    if not _qwen_siap():
        return {"model": model, "ok": False, "error": "Qwen not configured", "latency_ms": 0}
    import aiohttp
    msgs = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
    payload = {"model": QWEN_CLOUD_MODEL, "messages": msgs, "stream": False,
               "max_tokens": 2000, "temperature": 0.2}
    headers = {"Authorization": f"Bearer {QWEN_CLOUD_KEY}", "Content-Type": "application/json"}
    t0 = time.time()
    try:
        async with session.post(f"{QWEN_CLOUD_URL}/chat/completions", json=payload, headers=headers,
                                timeout=aiohttp.ClientTimeout(total=timeout)) as resp:
            if resp.status != 200:
                _qwen_mati(f"HTTP {resp.status}")
                return {"model": model, "ok": False, "error": f"Qwen HTTP {resp.status}", "latency_ms": int((time.time() - t0) * 1000)}
            data = await resp.json()
            content = (((data.get("choices") or [{}])[0]).get("message") or {}).get("content", "") or ""
            return {"model": model, "ok": bool(content.strip()), "response": content,
                    "error": "" if content.strip() else "kosong", "via": "qwen",
                    "latency_ms": int((time.time() - t0) * 1000)}
    except asyncio.TimeoutError:
        return {"model": model, "ok": False, "error": f"Qwen timeout {int(timeout)}s", "latency_ms": int((time.time() - t0) * 1000)}
    except Exception as e:
        _qwen_mati(type(e).__name__)
        return {"model": model, "ok": False, "error": f"Qwen {type(e).__name__}: {str(e)[:60]}", "latency_ms": int((time.time() - t0) * 1000)}


def _peta_nvidia(model: str) -> str:
    """Model tim Ollama cloud yang juga tersedia di NVIDIA NIM (diuji 21 Okt 2026: hanya nemotron-3-ultra yang cepat & menjawab).
    NVIDIA_PETA='nama_ollama=id_nim,...' menimpa; kosong / NVIDIA_MODE=off -> tidak ada jalur NVIDIA."""
    try:
        from core.brain import nvidia_nim as _nv
        if not _nv.aktif():
            return ""
    except Exception:                                              # noqa: BLE001
        return ""
    peta = os.environ.get("NVIDIA_PETA", "nemotron-3-ultra=nvidia/nemotron-3-ultra-550b-a55b")
    for kv in peta.split(","):
        k, _, v = kv.partition("=")
        if k.strip() and k.strip() == model:
            return v.strip()
    # 25 Okt 2026 (Pemilik: "harusnya panggilan tidak perlu sampai ke model lokal"): VPS dijeda (timeout 02:49 -> 5 mnt panel posisi
    # jatuh ke qwen lokal) atau tidak disetel -> model tim lain lewat NVIDIA_PETA_BAWAAN. VPS sehat -> tidak dipakai (jalur VPS seperti biasa).
    bawaan = os.environ.get("NVIDIA_PETA_BAWAAN", "").strip()
    if bawaan and not _vps_siap() and model != os.environ.get("ORCH_V2_LOKAL_MODEL", "qwen3:8b"):
        return bawaan
    return ""


async def _call_nvidia_sama(session, model: str, prompt: str, system: str, timeout: float) -> dict | None:
    """Cadangan MODEL YANG SAMA lewat NVIDIA NIM saat Ollama cloud kena batas — lebih baik daripada model pengganti VPS/lokal."""
    nim = _peta_nvidia(model)
    if not nim:
        return None
    from core.brain import nvidia_nim as _nv
    t0 = time.time()
    teks, _ = await _nv.panggil_async(session, prompt, system, timeout, model_id=nim, max_tokens=4096)
    if not teks:
        return None
    try:                                                           # bukan JSON -> lanjut ke cadangan berikutnya (jangan menghabiskan slot analis)
        from core.brain import orchestrator as _o1n
        if _o1n.ekstrak_json(teks) is None:
            log.warning("[ORCH_FALLBACK] model=%s NVIDIA menjawab bukan JSON -> cadangan berikutnya", model)
            return None
    except Exception:                                              # noqa: BLE001
        pass
    log.info("[ORCH_FALLBACK] model=%s -> NVIDIA (%s) %dms", model, nim, int((time.time() - t0) * 1000))
    return {"model": model, "ok": True, "response": teks, "via": "nvidia:" + nim, "error": "", "latency_ms": int((time.time() - t0) * 1000)}


async def _call_cloud(session, sem, model: str, prompt: str, system: str, timeout: float = MODEL_TIMEOUT) -> dict:
    if _CLOUD_MATI.get("t", 0) > time.time():                       # 21 Okt 2026: Ollama cloud dijeda -> model yang sama lewat NVIDIA bila ada
        _nvr = await _call_nvidia_sama(session, model, prompt, system, timeout)
        if _nvr:
            return _nvr
    _vps_ok = _vps_aktif()
    _lok_ok = _lokal()
    log.info("[ORCH_FALLBACK] model=%s | vps_aktif=%s | lokal=%s | cloud_mati_t=%s | vps_mati_t=%s",
             model, _vps_ok, _lok_ok, _CLOUD_MATI.get("t",0) > time.time(), _VPS_MATI.get("t",0) > time.time())
    if _vps_ok:
        log.info("[ORCH_FALLBACK] model=%s -> VPS", model)
        return await _call_vps(session, model, prompt, system, timeout)
    if _lok_ok:
        log.info("[ORCH_FALLBACK] model=%s -> LOKAL", model)
        return await _call_gemini_atau_lokal(session, model, prompt, system, timeout)
    if not OLLAMA_API_KEY and "ollama.com" in OLLAMA_CLOUD_URL:
        return {"model": model, "ok": False, "response": "", "error": "tanpa kunci AI", "latency_ms": 0}
    log.info("[ORCH_FALLBACK] model=%s -> CLOUD (Ollama Pro)", model)
    import aiohttp
    headers = {"Authorization": f"Bearer {OLLAMA_API_KEY}", "Content-Type": "application/json"}
    msgs = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
    # think=False: model berpikir menghabiskan num_predict untuk 'thinking' dan membalas kosong
    # think: gpt-oss mengabaikan False dan tetap berpikir panjang (balasan kosong bila token habis);
    # untuk keluarga itu pakai tingkat "low". Lainnya: False.
    think = "low" if model.startswith("gpt-oss") else False
    num_predict = 2400 if model.startswith("gpt-oss") else 1600
    # Keluarga glm-5.3 menulis penalaran di dalam balasan ("Let me analyze...") dan kehabisan token sebelum JSON
    # (6 Okt 2026: 8–9 dari 16 balasan bukan JSON pada 1600 token). Uji: 1600 token -> 0/4 valid, 2400 -> 2/4,
    # 3000 -> 3/4. think=True dicoba tetapi sesekali membalas kosong, jadi tidak dipakai.
    if model.startswith("glm-5.3"):
        num_predict = 4000 if model == "glm-5.3" else 3000
    elif model == "glm-5.2":
        num_predict = 3000          # Ketua V2/rapat/pertanggungjawaban: jawaban 5 KB terpotong di 1600 (notulen rapat 8 Okt kosong)
    elif model.startswith("minimax-m2"):
        num_predict = 3000          # membalas kosong (token habis untuk penalaran) pada 1600
    payload = {"model": model, "messages": msgs, "stream": False, "think": think,
               "options": {"num_predict": num_predict, "temperature": 0.2}}
    t0 = time.time()

    async def _cadangan(alasan: str) -> dict:
        """22 Okt 2026 (Pemilik: "ping saja, kalau tidak menjawab langsung pindah"): Ollama gagal/kosong/timeout -> cadangan di panggilan yang SAMA."""
        _vps2 = _vps_aktif() or _vps_siap()
        _lok2 = _lokal()
        log.warning("[ORCH_FALLBACK] model=%s CLOUD %s -> vps=%s lokal=%s", model, alasan, _vps2, _lok2)
        _nvr = await _call_nvidia_sama(session, model, prompt, system, timeout)
        if _nvr:
            return _nvr
        if _vps2:
            log.info("[ORCH_FALLBACK] model=%s CLOUD_FAIL -> VPS", model)
            return await _call_vps(session, model, prompt, system, timeout)
        _g = await _call_gemini(session, model, prompt, system, timeout)   # gratis: sebelum Qwen (berbayar per credit)
        if _g:
            log.info("[ORCH_FALLBACK] model=%s CLOUD_FAIL -> GEMINI (%s)", model, _g["via"])
            return _g
        if _qwen_siap():
            _qwen_tim_hitung(1)
            log.info("[ORCH_FALLBACK] model=%s CLOUD_FAIL -> QWEN (tim %d/%d hari ini)", model, _qwen_tim_hitung(), int(_envf("QWEN_TIM_MAKS_HARI", 15)))
            return await _call_qwen(session, model, prompt, system, timeout)
        if _lok2:
            log.info("[ORCH_FALLBACK] model=%s CLOUD_FAIL -> LOKAL", model)
            return await _call_gemini_atau_lokal(session, model, prompt, system, timeout)
        log.warning("[ORCH_FALLBACK] model=%s CLOUD_FAIL -> GAGAL (no fallback)", model)
        return {"model": model, "ok": False, "error": alasan, "latency_ms": int((time.time() - t0) * 1000)}

    _batas_ollama = min(float(timeout), _envf("ORCH_V2_OLLAMA_TIMEOUT_S", 30))
    async with sem:
        try:
            async with session.post(f"{OLLAMA_CLOUD_URL}/api/chat", json=payload, headers=headers,
                                    timeout=aiohttp.ClientTimeout(total=_batas_ollama)) as resp:
                if resp.status != 200:
                    _cloud_mati(resp.status)
                    alasan = f"HTTP {resp.status}"
                else:
                    data = await resp.json()
                    content = (data.get("message") or {}).get("content", "") or ""
                    if content.strip():
                        return {"model": model, "ok": True, "response": content, "error": "", "via": "ollama:" + model,
                                "latency_ms": int((time.time() - t0) * 1000)}
                    alasan = "kosong"
        except asyncio.TimeoutError:
            alasan = f"timeout {int(_batas_ollama)}s"
        except Exception as e:                                  # noqa: BLE001
            alasan = type(e).__name__ + ": " + str(e)[:60]
    return await _cadangan(alasan)


OLLAMA_LOCAL_URL = os.environ.get("OLLAMA_LOCAL_URL", "http://localhost:11434")


async def _call_local(session, model: str, prompt: str, system: str, timeout: float = 30, prio: str | None = None) -> dict:
    """Model lokal. Nama berlabel (mis. qwen2.5-coder:3b) dipanggil lewat Ollama lokal; sisanya lewat llm_server
    (GGUF, hanya satu model). Dulu keduanya ke llm_server dengan batas 8 dtk -> auditor selalu timeout."""
    import aiohttp
    msgs = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
    ollama = ":" in model
    t0 = time.time()
    if ollama:                                                  # PC Lucky (RTX 5070) lebih dulu bila siap; gagal/penuh -> Ollama Mac seperti biasa
        try:
            from core.brain import llm_lucky as _lk
            if _lk.siap() and not _lk.terlalu_panjang(prompt, system):
                _r = await _lk.chat(session, msgs, int(_envf("ORCH_V2_LUCKY_TOK", 700)), max(timeout, 60.0))
                if _r is not None:
                    _r["model"] = model
                    return _r
        except Exception:                                       # noqa: BLE001
            log.debug("[LUCKY] jalur Lucky gagal (pakai Mac)", exc_info=True)
    try:
        if ollama:
            payload = {"model": model, "messages": msgs, "stream": False, "keep_alive": os.environ.get("ORCH_V2_LOKAL_KEEPALIVE", "30m"),
                       "options": {"num_predict": 400, "temperature": 0.2}}
            if model == os.environ.get("ORCH_V2_LOKAL_MODEL", "qwen3:8b"):          # konteks sama dgn panggilan orkestra, agar Ollama tidak memuat ulang model
                payload["think"] = False; payload["options"]["num_ctx"] = int(_envf("ORCH_V2_LOKAL_CTX", 12288))
            url = f"{OLLAMA_LOCAL_URL}/api/chat"
        else:
            payload = {"model": model, "messages": msgs, "max_tokens": 700, "temperature": 0.2}
            url = f"{LOCAL_LLM_URL}/v1/chat/completions"
        from core.brain import llm_gate as _gate
        async with (_gate.giliran_async(prio) if ollama else _gate.giliran_async(maks_tunggu=0.0)), session.post(url, json=payload, timeout=aiohttp.ClientTimeout(total=timeout)) as resp:
            data = await resp.json()
            if ollama:
                content = (data.get("message") or {}).get("content", "") or ""
            else:
                content = (((data.get("choices") or [{}])[0]).get("message") or {}).get("content", "") or ""
            return {"model": model, "ok": bool(content.strip()), "response": content, "via": "lokal:" + model,
                    "error": "" if content.strip() else "kosong",
                    "latency_ms": int((time.time() - t0) * 1000)}
    except Exception as e:                                      # noqa: BLE001
        return {"model": model, "ok": False, "error": type(e).__name__ + ": " + str(e)[:60],
                "latency_ms": int((time.time() - t0) * 1000)}


async def _call_pemeriksa(session, m: dict, prompt: str, system: str, timeout: float) -> dict:
    """Auditor/pengawas: NVIDIA atau tim cloud; model lokal hanya bila semua jalur cloud gagal (25 Okt 2026)."""
    if m.get("local"):
        return await _call_local(session, m["name"], prompt, system, timeout)
    nama, t0 = m["name"], time.time()
    from core.brain import rute_peran as _rp                        # 1 Nov 2026: rantai lintas sumber per pemeriksa
    rr = await _rp.panggil(session, "auditor", nama, prompt, system, timeout,
                           valid=lambda r: _json_dari_teks(r.get("response", "")) is not None)
    if rr:
        return rr
    if nama.startswith("nvidia:"):
        from core.brain import nvidia_nim as _nv
        teks, _ = await _nv.panggil_async(session, prompt, system, timeout, model_id=nama[len("nvidia:"):], max_tokens=1200)
        if teks and _json_dari_teks(teks) is not None:
            return {"model": nama, "ok": True, "response": teks, "via": nama, "error": "", "latency_ms": int((time.time() - t0) * 1000)}
        cad = os.environ.get("PEMERIKSA_CADANGAN_MODEL", "deepseek-v4.1-flash").strip()
        log.info("[PEMERIKSA] %s tidak menjawab -> %s", nama, cad)
        r = await _call_cloud(session, asyncio.Semaphore(2), cad, prompt, system, timeout)
    else:
        r = await _call_cloud(session, asyncio.Semaphore(2), nama, prompt, system, timeout)
    r = dict(r, model=nama)
    if r.get("ok") or os.environ.get("PEMERIKSA_LOKAL_TERAKHIR", "on").strip().lower() == "off":
        return r
    mm = await _call_mimo(nama, prompt, system, timeout)            # 1 Nov 2026: MiMo sebelum model lokal
    if mm and _json_dari_teks(mm.get("response", "")) is not None:
        log.info("[PEMERIKSA] %s: jalur cloud gagal -> MIMO", nama)
        return mm
    log.warning("[PEMERIKSA] %s: semua jalur cloud gagal -> model lokal (cadangan terakhir)", nama)
    return dict(await _call_local(session, _PEMERIKSA_LOKAL[0], prompt, system, timeout), model=nama)


def _kritik_lokal(prompt: str) -> tuple[str, int, bool]:
    """Ringkasan temuan auditor (nama lama dipertahankan; model = AUDITOR, cloud bila disetel). (teks, ms, ok). Tidak melempar."""
    import aiohttp

    async def _go():
        async with aiohttp.ClientSession() as sess:
            return await _call_pemeriksa(sess, AUDITOR, prompt, "Kamu auditor ringkas. Balas HANYA JSON.", 40)
    try:
        r = asyncio.run(_go())
        return r.get("response", ""), int(r.get("latency_ms", 0)), bool(r.get("ok"))
    except Exception:                                           # noqa: BLE001
        return "", 0, False


def _analisis_lalu(n: int = 4) -> list[str]:
    """Analisis Ketua pada siklus entry sebelumnya (terbaru dulu), untuk deteksi pengulangan."""
    try:
        from core.brain import llm_team_stats as _l
        with open(_l.RUNS_PATH, encoding="utf-8", errors="replace") as f:
            baris = f.readlines()[-30:]
        out = []
        for ln in reversed(baris):
            try:
                r = json.loads(ln)
            except Exception:                                   # noqa: BLE001
                continue
            if r.get("jalur", "entry") != "entry":
                continue
            a = str((r.get("ketua") or {}).get("analysis") or "")
            if a:
                out.append(a)
            if len(out) >= n:
                break
        return out
    except Exception:                                           # noqa: BLE001
        return []


async def _stage_calls(session, sem, models: list[dict], prompt_fn, system: str,
                       timeout: float = MODEL_TIMEOUT, quorum: int | None = None, grace: float = 8.0,
                       valid=None, stage: str | None = None, ringkas=None) -> list[dict]:
    """Panggil semua model satu stage PARALEL. prompt_fn(model_dict) -> prompt (peran berbeda per model).

    quorum: begitu `quorum` model menjawab dengan isi, tunggu paling lama `grace` detik untuk sisanya lalu
    batalkan yang belum selesai (model besar kadang butuh 30-40 dtk; satu model lambat tidak boleh menahan
    seluruh pipeline). None = tunggu semua sampai timeout."""
    log.info("[STAGE_CALLS] stage=%s input_models=%d lokal=%s vps_aktif=%s cloud_mati=%s",
             stage or "?", len(models), _lokal(), _vps_aktif(), _CLOUD_MATI.get("t",0) > time.time())
    if _lokal() and stage in ("analis_pasar", "penantang", "risk_reviewer", "juri") and _WAJIB_PAIRS.get():
        _pf0, _stg = prompt_fn, stage
        prompt_fn = lambda m: _pf0(m) + _akhiran_wajib() + _akhiran_stage(_stg)   # noqa: E731
    if _lokal():                                                  # mode lokal: model lokal tunggal & berantre -> kurangi panel per stage, longgarkan waktu
        k = 1 if stage == "panel_posisi" else int(_envf("ORCH_V2_LOKAL_K", 2))
        _before = len(models)
        models = models[:max(1, k)]
        log.info("[STAGE_CALLS] stage=%s LOKAL_MODE: models trimmed %d->%d (k=%d)", stage or "?", _before, len(models), k)
        timeout = max(timeout, _envf("ORCH_V2_LOKAL_T", 420)); grace = max(grace, timeout)
        if quorum is not None:
            quorum = min(quorum, len(models))

    try:
        jalur_hold = live._jalur_var.get() == "hold"
    except Exception:                                               # noqa: BLE001
        jalur_hold = False
    # Jalur HOLD (keputusan atas posisi terbuka) harus cepat: tetap memakai kuorum+grace lama dan tidak mengulang. Jalur ENTRY boleh pelan: tunggu semua.
    tunggu_semua = os.environ.get("ORCH_V2_TUNGGU_SEMUA", "1").strip().lower() not in ("0", "false", "off", "no") and not jalur_hold
    ulang = os.environ.get("ORCH_V2_ULANG_SEKALI", "1").strip().lower() not in ("0", "false", "off", "no") and not _lokal() and not jalur_hold
    if tunggu_semua:
        quorum = None                                               # tiap divisi menunggu SEMUA anggotanya (batas waktu per panggilan tetap berlaku): tidak ada yang terpotong/tertinggal

    def _pantas(r):
        if not r.get("ok"):
            return False
        if valid is None:
            return True
        try:
            return bool(valid(r))
        except Exception:                                           # noqa: BLE001
            return False

    async def _panggil(m, prompt):
        if m.get("gemini"):                                         # analis Gemini: kumpulan model "bayangan" (rotasi kuota gratis)
            from core.brain import gemini_cadangan as _gemb
            t0g = time.time()
            teks, gm = await _gemb.panggil_async(session, prompt, system, "bayangan", float(m.get("timeout", 45)))
            return {"model": m["name"], "ok": bool(teks), "response": teks or "", "via": "gemini:" + gm,
                    "error": "" if teks else "gemini habis/gagal", "latency_ms": int((time.time() - t0g) * 1000)}
        if m.get("nvidia"):                                         # analis NVIDIA NIM (bayangan)
            from core.brain import nvidia_nim as _nv
            t0n = time.time()
            teks, nm_ = await _nv.panggil_async(session, prompt, system, float(m.get("timeout", 60)))
            return {"model": m["name"], "ok": bool(teks), "response": teks or "", "via": "nvidia:" + nm_,
                    "error": "" if teks else "nvidia mati/kuota/gagal", "latency_ms": int((time.time() - t0n) * 1000)}
        if m.get("local"):
            return await _call_local(session, m["name"], prompt, system, float(m.get("timeout", 30)), "rendah" if m.get("cadangan") else None)
        from core.brain import rute_peran as _rp                    # 1 Nov 2026: model terbaik tiap sumber dulu, tersebar antar anggota
        rr = await _rp.panggil(session, stage, m["name"], prompt, system, timeout, _idx.get(id(m)) if len(models) > 1 else None, valid)
        if rr:
            return rr
        return await _call_cloud(session, sem, m["name"], prompt, system, timeout)

    async def one(m):
        live.event(stage, m["name"], "working")
        p0 = prompt_fn(m)
        r = await _panggil(m, p0)
        if ulang and not m.get("local") and not _pantas(r) and "imeout" not in str(r.get("error", "")) and (r.get("latency_ms") or 0) < timeout * 700:
            r2 = await _panggil(m, p0 + "\n\nBALASAN SEBELUMNYA KOSONG/TIDAK VALID. Balas HANYA SATU objek JSON valid sesuai skema; jangan menyalin contoh format.")
            if _pantas(r2):
                r2["latency_ms"] = (r2.get("latency_ms") or 0) + (r.get("latency_ms") or 0)
                r2["diulang"] = True
                r = r2
        return r

    _idx = {id(m): i for i, m in enumerate(models)}
    tasks = {asyncio.ensure_future(one(m)): m for m in models}
    hasil: dict = {}
    pending = set(tasks)
    ok_n, deadline = 0, None
    while pending:
        wait_t = None if deadline is None else max(0.0, deadline - time.time())
        done, pending = await asyncio.wait(pending, timeout=wait_t, return_when=asyncio.FIRST_COMPLETED)
        for d in done:
            try:
                r = d.result()
            except Exception as e:                                  # noqa: BLE001
                r = {"model": tasks[d]["name"], "ok": False, "error": "galat: " + str(e)[:60], "latency_ms": 0}
            if r.get("ok") and valid is not None:
                try:
                    pantas = bool(valid(r))
                except Exception:                                   # noqa: BLE001
                    pantas = False
                if not pantas:
                    r["ok"], r["error"] = False, "bukan JSON/struktur yang diharapkan"
            hasil[d] = r
            ok_n += 1 if r.get("ok") else 0
            teks = None
            if r.get("ok") and ringkas is not None:
                try:
                    teks = ringkas(r)
                except Exception:                                   # noqa: BLE001
                    teks = None
            live.event(stage, r.get("model", tasks[d]["name"]), "ok" if r.get("ok") else "gagal",
                       ms=r.get("latency_ms"), teks=teks or (None if r.get("ok") else str(r.get("error", ""))[:120]))
        if quorum is not None and ok_n >= quorum and deadline is None:
            deadline = time.time() + grace
        if deadline is not None and time.time() >= deadline and pending:
            break
    for t in pending:
        t.cancel()
        hasil[t] = {"model": tasks[t]["name"], "ok": False, "error": "dibatalkan (kuorum tercapai)",
                    "latency_ms": int(timeout * 1000)}
        live.event(stage, tasks[t]["name"], "dibatalkan", ms=int(timeout * 1000), teks="dibatalkan: kuorum tercapai")
    out = []
    for t, m in tasks.items():
        r = hasil.get(t) or {"model": m["name"], "ok": False, "error": "tidak ada hasil", "latency_ms": 0}
        r["role"] = m.get("role")
        out.append(r)
    return out


def _ringkas_stage(results: list[dict], parsed_ok: int | None = None) -> dict:
    ok = sum(1 for r in results if r.get("ok"))
    return {"models": parsed_ok if parsed_ok is not None else ok, "dikirim": len(results),
            "latency_ms": max((r.get("latency_ms", 0) for r in results), default=0)}


# ════════════════════════════════════════════════════════
# BLOK DATA UNTUK PROMPT (data nyata dari konteks bot)
# ════════════════════════════════════════════════════════

def _teknikal(pair: str) -> str:
    try:
        from core.brain.tech_indicators import get_pair_technicals
        return get_pair_technicals(pair) or ""
    except Exception:
        return ""


def _riwayat(pair: str) -> str:
    try:
        from core.brain.llm_memory import get_pair_history_context
        h = get_pair_history_context(pair) or ""
        return " ".join(h.split())[:160]
    except Exception:
        return ""


_ANGKA_K = __import__("re").compile(r"(?<![\w.])-?\d+[.,]\d+(?![\w.])")


def _validasi_klaim(keputusan: dict, prompt: str) -> dict | None:
    """Cek angka desimal yang dikutip Ketua (analysis + alasan entry/exit) terhadap prompt yang diterimanya.
    Entry yang alasannya >= 50% angka karangan (minimal 2 angka) DIBUANG — keputusan berdasar data palsu. Exit hanya ditandai.
    Ringkasan halusinasi dicatat di trace untuk kartu skor/dashboard. VALIDASI_KLAIM=off mematikan."""
    if not prompt or os.environ.get("VALIDASI_KLAIM", "on").strip().lower() == "off":
        return None
    ada = {x.replace(",", ".") for x in _ANGKA_K.findall(prompt)}

    def _karang(teks: str) -> tuple[int, int]:
        a = [x.replace(",", ".") for x in _ANGKA_K.findall(teks or "")]
        return len(a), sum(1 for x in a if x not in ada and x.lstrip("-") not in ada)

    n_all, s_all = _karang(json.dumps(keputusan.get("analysis") or "", ensure_ascii=False))
    dibuang, tanda = [], []
    sisa = []
    for e in keputusan.get("entries") or []:
        if not isinstance(e, dict):
            sisa.append(e)
            continue
        n, k = _karang(str(e.get("reason") or e.get("alasan") or ""))
        n_all, s_all = n_all + n, s_all + k
        if n >= 2 and k / n >= 0.5:
            dibuang.append({"pair": e.get("pair"), "angka": n, "karangan": k})
            log.warning("[ORCH_V2] VALIDASI KLAIM: entry %s dibuang — %d dari %d angka di alasannya tidak ada di data", e.get("pair"), k, n)
            continue
        sisa.append(e)
    keputusan["entries"] = sisa
    for x in keputusan.get("exits") or []:
        if isinstance(x, dict):
            n, k = _karang(str(x.get("reason") or ""))
            n_all, s_all = n_all + n, s_all + k
            if n >= 2 and k / n >= 0.5:
                tanda.append(x.get("pair"))
    return {"angka": n_all, "karangan": s_all, "halusinasi_pct": round(100 * s_all / n_all) if n_all else None,
            "entry_dibuang": dibuang, "exit_ditandai": tanda}


def _faktor_karakter() -> float:
    try:
        from core.brain import kurva_belajar as _kb
        return _kb.faktor_karakter()
    except Exception:                                              # noqa: BLE001
        return 1.0


def _mulai_scan_jev(shortlist: list[dict], sentiment: dict, risk: dict, jalur: str, gerbang_tutup: str) -> None:
    """Scan Jev di utas latar: tidak menunda siklus dan tidak pernah memengaruhi keputusan siklus ini."""
    try:
        from core.brain import jev as _jv, jev_evaluasi as _jve
        if jalur != "entry" or gerbang_tutup or not shortlist or not _jv.aktif():
            return
        daftar = [dict(s) for s in shortlist]
        baris = []
        for s in daftar:
            try:
                baris.append(_baris_kandidat(s, risk or {}))
            except Exception:                                          # noqa: BLE001
                baris.append(f"- {s.get('pair')} harga={s.get('price')}")
        konteks = f"SENTIMEN: {(sentiment or {}).get('label', '?')} ({(sentiment or {}).get('score', 0)})"
        threading.Thread(target=_jv.scan_nilai, args=(daftar, baris, konteks), name="jev_scan", daemon=True).start()
        _jve.perbarui_latar()
    except Exception:                                                  # noqa: BLE001
        log.debug("[JEV] scan tidak dimulai", exc_info=True)


def _ketua_penuh() -> bool:
    from core.brain import v2_tier as _vt_p
    return _vt_p.ketua_penuh()


def _catat_belajar_bayangan(s: dict, panel: dict, run_id: str, path: str | None = None) -> None:
    """Pilihan trade belajar saat Ketua penuh: harga dan fiturnya dicatat agar data belajar tetap ada tanpa biaya."""
    pair = str(s.get("pair"))
    baris = {"ts": round(time.time(), 1), "run_id": run_id, "pair": pair, "arah": "short" if str(s.get("arah") or "").lower() == "short" else "long",
             "harga": s.get("price"), "skenario": s.get("skenario"), "juri": (panel.get("jury") or {}).get(pair), "net_rr": ((panel.get("biaya") or {}).get(pair) or {}).get("net_rr")}
    try:
        tujuan = path or os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "data", "brain", "belajar_bayangan.jsonl")
        with open(tujuan, "a", encoding="utf-8") as f:
            f.write(json.dumps(baris, ensure_ascii=False) + "\n")
        log.info("[ORCH_V2] trade belajar bayangan (tanpa order): %s %s", pair, baris["arah"])
    except OSError:
        log.debug("[ORCH_V2] catat belajar bayangan gagal", exc_info=True)


def _ambang_juri_entry(e: dict) -> float:
    """Ambang juri audit: pola pemenang (POLA_MIN_JURY) < trade belajar (BELAJAR_MIN_JURY) < entry biasa (MIN_JURY_BUY)."""
    if e.get("pola_pemenang"):
        return _envf("POLA_MIN_JURY", 25.0)
    if e.get("belajar"):
        return _envf("BELAJAR_MIN_JURY", 35.0)
    return MIN_JURY_BUY


def _teks_bukti(s: dict) -> str:
    """Bukti setup sendiri (memori sebagai sumber keputusan) untuk baris kandidat."""
    out = ""
    try:
        from core.brain import bukti_setup as _bs
        t = _bs.teks(s)
        out += ("\n    " + t) if t else ""
        tk = _bs.teks_kualitas(s, s.get("gaya"))
        out += ("\n    " + tk) if tk else ""
    except Exception:                                              # noqa: BLE001
        pass
    try:                                                           # trade masa lalu paling mirip (kNN) beserta hasilnya
        from core.brain import trade_serupa as _ts
        t2 = _ts.teks(s)
        out += ("\n    " + t2) if t2 else ""
    except Exception:                                              # noqa: BLE001
        pass
    try:                                                           # posisi trader di perpetual Bybit (konteks, belum berbobot)
        from core.exchange import bybit_derivatif as _bdt
        t4 = _bdt.teks(s.get("derivatif"), "short" if str(s.get("arah") or "").lower() == "short" else "long")
        out += ("\n    " + t4) if t4 else ""
    except Exception:                                              # noqa: BLE001
        pass
    try:                                                           # sinyal GC4 pair ini + statistik historis 1-5 tahun
        from core.brain import bukti_historis as _bh
        t3 = _bh.teks_kandidat(s)
        out += ("\n    " + t3) if t3 else ""
    except Exception:                                              # noqa: BLE001
        pass
    return out


def _baris_kandidat(s: dict, risk: dict) -> str:
    pair = s.get("pair", "?")
    ps = (risk.get("pair_scores") or {}).get(pair, {})
    chg = _num(s.get("change_24h"))
    return ("- {pair}{arah} setup={setup} harga={price:.6g} RSI={rsi:.0f} vol_ratio={vr:.1f}x ATR={atr:.1f}% 24j={chg}"
            " mem={wr}%({n}) | {tech} {hist}").format(
        arah=" ARAH=SHORT" if str(s.get("arah") or "").lower() == "short" else "",
        pair=pair, setup=s.get("setup") or "-", price=_num(s.get("price"), 0) or 0, rsi=_num(s.get("rsi"), 50) or 50,
        vr=_num(s.get("vol_ratio"), 0) or 0, atr=_num(s.get("atr_pct"), 0) or 0,
        chg=("%+.1f%%" % chg) if chg is not None else "?", wr=ps.get("wr", 0), n=ps.get("n", ps.get("trades", 0)),
        tech=_teknikal(pair) or "teknikal: tidak tersedia", hist=_riwayat(pair)).strip() + (("\n    " + s["skenario_teks"]) if s.get("skenario_teks") else "") + (
        (" | bias_searah=%+d (pasar condong %s)" % (s["bias_searah"], s.get("condong_pasar"))) if s.get("bias_searah") is not None else "") + _teks_bukti(s)


def _teks_gaya_posisi(p: dict) -> str:
    g = p.get("gaya")
    if not g:
        return ""
    try:
        from core.brain import gaya_adaptif as _ga
        pr = _ga.profil(g)
        hold = _num(p.get("hold_min"), 0) or 0
        stat = "baru" if hold < pr["min_hold"] else ("wajar" if hold < pr["review"] else ("perlu tinjauan" if hold < pr["max_hold"] else "melewati horizon"))
        return f" gaya={pr['label']} (horizon {pr['min_hold']}-{pr['max_hold']} mnt; umur {hold:.0f} mnt = {stat})"
    except Exception:                                              # noqa: BLE001
        return f" gaya={g}"


def _baris_posisi(p: dict) -> str:
    return ("- {pair}{arah} pnl={pnl:+.2f}% hold={hold:.0f}m puncak={peak} turun_dari_puncak={ret} "
            "jarak_ke_SL={dsl} alasan_masuk={why}{gaya}").format(
        gaya=_teks_gaya_posisi(p),
        arah=" [SHORT: untung bila harga TURUN]" if str(p.get("direction") or "long").lower() == "short" else "",
        pair=p.get("pair", "?"), pnl=_num(p.get("pnl_pct"), 0) or 0, hold=_num(p.get("hold_min"), 0) or 0,
        peak=p.get("peak_pct", "?"), ret=p.get("retrace_from_peak", "?"),
        dsl=_jarak_sl(p), why=" ".join(str(p.get("entry_reason", "") or "?").split())[:90])


def _jarak_sl(p: dict) -> str:
    cur, sl = _num(p.get("current_price")), _num(p.get("stop_loss"))
    if cur and sl and sl > 0:
        if str(p.get("direction") or "long").lower() == "short":
            return "%.1f%%" % ((sl / cur - 1) * 100)
        return "%.1f%%" % ((cur / sl - 1) * 100)
    return "?"


def _blok_pasar(context: dict, sentiment: dict) -> str:
    fng = context.get("fng") or {}
    fv = fng.get("value", fng.get("fng_value", "?"))
    lines = [
        f"REGIME={context.get('regime', '?')} | Fear&Greed={fv} ({fng.get('label', fng.get('fng_label', '?'))}) "
        f"| sentimen berita={sentiment.get('label', '?')} ({_num(sentiment.get('score'), 0):+.2f}): "
        f"{str(sentiment.get('summary', ''))[:160]}",
    ]
    news = context.get("news_items") or []
    if news:
        lines.append("BERITA TERKINI:")
        for n in news[-8:]:
            lines.append(f"- [{n.get('sentiment', '?')}] {str(n.get('title', ''))[:110]}")
    return "\n".join(lines)


_ATURAN_DATA = ("ATURAN: alasan SATU kalimat pendek per pair (maks 25 kata). Gunakan HANYA data di atas. Data yang tidak ada (mis. order book, funding, berita spesifik) "
                "JANGAN dikarang: tulis 'data tidak ada' dan beri skor netral 0.5 untuk aspek itu.")


# ════════════════════════════════════════════════════════
# SISTEM PROMPT PER STAGE
# ════════════════════════════════════════════════════════

SYSTEM_ANALIS_PASAR = (_fil.untuk("analis") + "Kamu analis pasar crypto. Nilai setiap pair untuk peluang di ARAH-nya (tanpa tanda = LONG/naik; ARAH=SHORT = turun) dalam horizon GAYA-nya. "
                       'Balas HANYA JSON: {"pairs":[{"pair":"BTC/USDT","score":0.0-1.0,"reason":"..."}]}')
SYSTEM_ANALIS_KONTEKS = ("Kamu analis konteks pasar crypto. "
                         'Balas HANYA JSON: {"context_score":0.0-1.0,"label":"BULLISH|NEUTRAL|BEARISH",'
                         '"reasons":["..."],"risk_events":["..."]}')
SYSTEM_PENANTANG = (_fil.untuk("penantang") + "Kamu devil's advocate: cari alasan KUAT untuk MEMBATALKAN tiap entry yang diusulkan. "
                    'Balas HANYA JSON: {"pairs":[{"pair":"X/USDT","cancel_score":0.0-1.0,"reasons":["..."]}]} '
                    "Skala: kandidat yang wajar ~0.2-0.5. cancel_score >= 0.85 HANYA bila ada bukti konkret (angka/kondisi) di data "
                    "yang membuat entry jelas merugikan; kecurigaan umum atau 'oversold bisa lanjut turun' bukan bukti.")
SYSTEM_RISK = (_fil.untuk("risk") + "Kamu risk reviewer. Nilai rencana (SL/TP/ukuran) tiap pair. "
               'Balas HANYA JSON: {"pairs":[{"pair":"X/USDT","risk_score":0.0-1.0,"max_loss_pct":<angka dari sl_pct>,'
               '"sl_ok":true,"warnings":["..."]}]}')
SYSTEM_JURI = (_fil.untuk("juri") + "Kamu juri: bandingkan argumen analis, penantang, dan risk reviewer per pair. "
               'Balas HANYA JSON: {"pairs":[{"pair":"X/USDT","buy_score":0-100,"confidence":0.0-1.0,'
               '"key_factors":["..."]}]}')
SYSTEM_POSISI = (_fil.untuk("posisi") + "Kamu peninjau posisi terbuka. Untuk tiap posisi nilai apakah tesis awal masih berlaku. "
                 'Balas HANYA JSON: {"pairs":[{"pair":"X/USDT","thesis_valid":true,"hint":"HOLD|EXIT|TIGHTEN",'
                 '"reason":"..."}]}')
SYSTEM_POSISI_PENANTANG = (_fil.untuk("posisi") + "Kamu penantang posisi terbuka: cari bukti BAHWA TESIS SUDAH BATAL. "
                           'Balas HANYA JSON: {"pairs":[{"pair":"X/USDT","invalidated":false,"reason":"..."}]}')
SYSTEM_POSISI_RISK = (_fil.untuk("risk") + "Kamu risk reviewer posisi terbuka: nilai kedekatan ke stop dan risiko lanjutan. "
                      'Balas HANYA JSON: {"pairs":[{"pair":"X/USDT","near_sl":false,"risk_note":"..."}]}')
SYSTEM_AUDIT = (_fil.untuk("auditor") + "Kamu auditor. Periksa apakah keputusan konsisten dengan data mentah dan tidak mengandung "
                'halusinasi atau anomali. Balas HANYA JSON: {"pass":true,"issues":["..."],"anomalies":["..."]}')


def _daftar_pair_json(parsed: Any) -> list[dict]:
    if isinstance(parsed, dict):
        v = parsed.get("pairs")
        if isinstance(v, list):
            return [x for x in v if isinstance(x, dict) and x.get("pair")]
    return []


# ════════════════════════════════════════════════════════
# STAGE
# ════════════════════════════════════════════════════════

def _pj(r: dict) -> Any:
    return _json_dari_teks(r.get("response", ""))


def _msg_analis(r: dict) -> str | None:
    it = [x for x in _daftar_pair_json(_pj(r)) if _num(x.get("score")) is not None]
    if not it:
        return None
    it.sort(key=lambda x: _num(x.get("score")))
    lo, hi = it[0], it[-1]
    return (f"Terbaik {hi.get('pair')} {_num(hi.get('score')):.2f}: {str(hi.get('reason', ''))[:100]} | "
            f"terburuk {lo.get('pair')} {_num(lo.get('score')):.2f}: {str(lo.get('reason', ''))[:70]}")


def _msg_konteks(r: dict) -> str | None:
    p = _pj(r)
    if not isinstance(p, dict):
        return None
    rs = (p.get("reasons") or [""])[0]
    rk = (p.get("risk_events") or [""])[0]
    return f"{p.get('label', '?')} ({_num(p.get('context_score'), 0.5):.2f}): {str(rs)[:110]}" + (f" | risiko: {str(rk)[:90]}" if rk else "")


def _msg_penantang(r: dict) -> str | None:
    it = [x for x in _daftar_pair_json(_pj(r)) if _num(x.get("cancel_score")) is not None]
    if not it:
        return None
    t = max(it, key=lambda x: _num(x.get("cancel_score")))
    return f"Paling ingin batalkan {t.get('pair')} ({_num(t.get('cancel_score')):.2f}): {str((t.get('reasons') or [''])[0])[:130]}"


def _msg_risk(r: dict) -> str | None:
    it = [x for x in _daftar_pair_json(_pj(r)) if _num(x.get("risk_score")) is not None]
    if not it:
        return None
    t = max(it, key=lambda x: _num(x.get("risk_score")))
    return f"Risiko tertinggi {t.get('pair')} ({_num(t.get('risk_score')):.2f}, rugi maks {t.get('max_loss_pct')}%): {str((t.get('warnings') or [''])[0])[:110]}"


def _msg_juri(r: dict) -> str | None:
    it = [x for x in _daftar_pair_json(_pj(r)) if _num(x.get("buy_score")) is not None]
    if not it:
        return None
    t = max(it, key=lambda x: _num(x.get("buy_score")))
    return f"Skor beli tertinggi {t.get('pair')} {_num(t.get('buy_score')):.0f} (dari {len(it)} pair)"


def _msg_posisi(r: dict) -> str | None:
    it = _daftar_pair_json(_pj(r))
    if not it:
        return None
    out = []
    for x in it[:3]:
        if "hint" in x:
            out.append(f"{x.get('pair')}: {str(x.get('hint'))[:8]} — {str(x.get('reason', ''))[:70]}")
        elif "invalidated" in x:
            out.append(f"{x.get('pair')}: {'tesis BATAL' if x.get('invalidated') else 'tesis utuh'} — {str(x.get('reason', ''))[:60]}")
        else:
            out.append(f"{x.get('pair')}: {'dekat SL' if x.get('near_sl') else 'aman'} — {str(x.get('risk_note', ''))[:60]}")
    return " | ".join(out)


def _min_resp(models) -> int:
    return max(1, min(MIN_RESPONDERS, len(models)))


async def _stage1(session, sem, cand_text: str, pasar: str, cand_pairs: list[str], models: list[dict] | None = None) -> tuple[dict, list[dict]]:
    def prompt(m):
        return (f"{pasar}\n\nKANDIDAT (hanya ini yang boleh dinilai):\n{cand_text}\n\n"
                f"PERANMU: {m['desc']}.\n{_ATURAN_DATA}")
    models = models or ANALIS_PASAR
    res = await _stage_calls(session, sem, models, prompt, SYSTEM_ANALIS_PASAR, T_ANALIS, quorum=min(5, len(models)), grace=G_ANALIS,
                              stage="analis_pasar", ringkas=_msg_analis, valid=lambda r: bool(_daftar_pair_json(_json_dari_teks(r["response"]))))
    scores: dict[str, list[dict]] = {p: [] for p in cand_pairs}
    parsed_ok = 0
    for r in res:
        if not r.get("ok"):
            continue
        items = _daftar_pair_json(_json_dari_teks(r["response"]))
        if not items:
            r["ok"], r["error"] = False, "bukan JSON/pairs"
            continue
        parsed_ok += 1
        for it in items:
            pair = str(it.get("pair"))
            sc = _num(it.get("score"))
            if pair in scores and sc is not None:
                scores[pair].append({"role": r.get("role"), "model": r["model"], "score": max(0.0, min(1.0, sc)),
                                     "reason": str(it.get("reason", ""))[:160]})
    return {"scores": scores, "summary": _ringkas_stage(res, parsed_ok), "results": res}, res


async def _stage2(session, sem, pasar: str, cand_text: str) -> tuple[dict, list[dict]]:
    def prompt(m):
        return f"{pasar}\n\nKANDIDAT:\n{cand_text}\n\nPERANMU: {m['desc']}.\n{_ATURAN_DATA}"
    res = await _stage_calls(session, sem, ANALIS_KONTEKS, prompt, SYSTEM_ANALIS_KONTEKS, T_KONTEKS, quorum=min(2, len(ANALIS_KONTEKS)), grace=G_KONTEKS,
                              stage="analis_konteks", ringkas=_msg_konteks, valid=lambda r: isinstance(_json_dari_teks(r["response"]), dict))
    ctxs = []
    for r in res:
        if not r.get("ok"):
            continue
        p = _json_dari_teks(r["response"])
        if isinstance(p, dict):
            ctxs.append({"role": r.get("role"), "score": _num(p.get("context_score"), 0.5),
                         "label": str(p.get("label", ""))[:12],
                         "reasons": [str(x)[:120] for x in (p.get("reasons") or [])[:3]],
                         "risk_events": [str(x)[:120] for x in (p.get("risk_events") or [])[:3]]})
        else:
            r["ok"], r["error"] = False, "bukan JSON"
    avg = sum(c["score"] for c in ctxs) / len(ctxs) if ctxs else None
    return {"context_score": avg, "contexts": ctxs, "summary": _ringkas_stage(res, len(ctxs)), "results": res}, res


def _per_model(by_pair: dict, key: str) -> dict:
    """{pair: [{model, <key>}]} -> {model: {pair: nilai}}."""
    out: dict[str, dict[str, float]] = {}
    for pair, items in (by_pair or {}).items():
        for it in items:
            v = it.get(key)
            if it.get("model") and v is not None:
                out.setdefault(it["model"], {})[pair] = round(float(v), 3)
    return out


def _rata_skor(s1: dict, pair: str) -> float | None:
    v = [x["score"] for x in s1["scores"].get(pair, [])]
    return sum(v) / len(v) if v else None


async def _stage3(session, sem, cand_pairs: list[str], cand_text: str, s1: dict, s2: dict, models: list[dict] | None = None) -> dict:
    ring = []
    for p in cand_pairs:
        a = _rata_skor(s1, p)
        alasan = "; ".join(f"{x['role']}={x['score']:.2f}: {x['reason'][:70]}" for x in s1["scores"].get(p, [])[:4])
        ring.append(f"- {p}: skor analis rata-rata={('%.2f' % a) if a is not None else 'n/a'} | {alasan}")
    konteks = (f"konteks skor={('%.2f' % s2['context_score']) if s2.get('context_score') is not None else 'n/a'}; "
               f"risiko={[e for c in s2.get('contexts', []) for e in c['risk_events']][:4]}")

    def prompt(m):
        return (f"ENTRY YANG DIUSULKAN (cari alasan membatalkan):\n" + "\n".join(ring) +
                f"\n\nDATA MENTAH:\n{cand_text}\n\n{konteks}\n\nFOKUSMU: {m['desc']}.\n{_ATURAN_DATA}")
    models = models or PENANTANG
    res = await _stage_calls(session, sem, models, prompt, SYSTEM_PENANTANG, T_PENANTANG, quorum=min(2, len(models)), grace=G_PENANTANG,
                              stage="penantang", ringkas=_msg_penantang, valid=lambda r: bool(_daftar_pair_json(_json_dari_teks(r["response"]))))
    votes: dict[str, list[dict]] = {p: [] for p in cand_pairs}
    responders = 0
    for r in res:
        if not r.get("ok"):
            continue
        items = _daftar_pair_json(_json_dari_teks(r["response"]))
        if not items:
            r["ok"], r["error"] = False, "bukan JSON/pairs"
            continue
        responders += 1
        for it in items:
            pair = str(it.get("pair"))
            cs = _num(it.get("cancel_score"))
            if pair in votes and cs is not None:
                votes[pair].append({"model": r["model"], "role": r.get("role"), "cancel": max(0.0, min(1.0, cs)),
                                    "reasons": [str(x)[:140] for x in (it.get("reasons") or [])[:3]]})
    veto: dict[str, dict] = {}
    for p, vs in votes.items():
        n_batal = sum(1 for v in vs if v["cancel"] >= VETO_THRESHOLD)
        # veto: >=2 suara batal DAN mayoritas dari penantang yang menilai pair itu
        if n_batal >= min(2, len(models)) and n_batal / max(1, len(vs)) > 0.5:
            veto[p] = {"suara_batal": n_batal, "dari": len(vs),
                       "alasan": [r for v in vs if v["cancel"] >= VETO_THRESHOLD for r in v["reasons"]][:3]}
    return {"votes": votes, "veto": veto, "responders": responders, "summary": _ringkas_stage(res, responders),
            "results": res}


def _rencana_python(s: dict, equity: float) -> dict:
    """SL/TP/ukuran dari Python (aturan yang sama dengan jalur V1) — dipakai risk reviewer."""
    try:
        from core.brain.orchestrator import calculate_sl_tp, calculate_position_size
        sl, tp = calculate_sl_tp(float(s.get("price", 0)), float(s.get("atr_pct", 3) or 3), pair=s.get("pair", ""))
        try:
            if _cpf.aktif():                                           # v3.1: SL rencana dijepit ke batas (risk reviewer menilai angka yang benar-benar dipakai)
                sl_b, st_b = _cpf.jepit_sl(sl)
                if st_b in ("dijepit", "dilebarkan"):
                    tp = round(tp * sl_b / sl, 2) if sl else tp
                    sl = round(sl_b, 2)
        except Exception:                                              # noqa: BLE001
            pass
        size = calculate_position_size(equity, sl)
    except Exception:
        sl, tp, size = 3.0, 6.0, round(equity * 0.125, 2)
    return {"pair": s.get("pair"), "price": s.get("price"), "sl_pct": sl, "tp_pct": tp,
            "rr": round(tp / sl, 2) if sl else None, "size_usdt": size}


async def _stage4(session, sem, rencana: list[dict], cand_text: str, equity: float) -> dict:
    baris = [f"- {r['pair']}: harga={r['price']} SL={r['sl_pct']}% TP={r['tp_pct']}% R:R={r['rr']} ukuran=${r['size_usdt']}"
             for r in rencana]

    def prompt(m):
        return (f"EQUITY=${equity:.2f}. RENCANA ENTRY (SL/TP/ukuran sudah ditetapkan sistem):\n" + "\n".join(baris) +
                f"\n\nDATA MENTAH:\n{cand_text}\n\nFOKUSMU: {m['desc']}.\n{_ATURAN_DATA}")
    res = await _stage_calls(session, sem, RISK_REVIEWER, prompt, SYSTEM_RISK, T_RISK, quorum=1, grace=G_RISK,
                              stage="risk_reviewer", ringkas=_msg_risk, valid=lambda r: bool(_daftar_pair_json(_json_dari_teks(r["response"]))))
    reviews: dict[str, list[dict]] = {r["pair"]: [] for r in rencana}
    resp = 0
    for r in res:
        if not r.get("ok"):
            continue
        items = _daftar_pair_json(_json_dari_teks(r["response"]))
        if not items:
            r["ok"], r["error"] = False, "bukan JSON/pairs"
            continue
        resp += 1
        for it in items:
            pair = str(it.get("pair"))
            if pair in reviews:
                reviews[pair].append({"model": r["model"], "risk": _num(it.get("risk_score"), 0.5),
                                      "max_loss": _num(it.get("max_loss_pct")), "sl_ok": it.get("sl_ok"),
                                      "warnings": [str(x)[:120] for x in (it.get("warnings") or [])[:2]]})
    blok = {}
    for p, rv in reviews.items():
        tinggi = [x for x in rv if (x["risk"] or 0) >= RISK_BLOCK_SCORE]
        if rv and len(tinggi) == len(rv) and len(rv) >= min(2, len(RISK_REVIEWER)):        # semua reviewer setuju: terlalu berisiko
            blok[p] = [w for x in tinggi for w in x["warnings"]][:3]
    return {"reviews": reviews, "block": blok, "responders": resp, "summary": _ringkas_stage(res, resp),
            "results": res}


async def _stage5(session, sem, cand_pairs: list[str], s1: dict, s2: dict, s3: dict, s4: dict) -> dict:
    ring = []
    for p in cand_pairs:
        a = _rata_skor(s1, p)
        cv = [v["cancel"] for v in s3["votes"].get(p, [])]
        rk = [x["risk"] for x in s4["reviews"].get(p, []) if x.get("risk") is not None]
        ring.append(f"- {p}: analis={('%.2f' % a) if a is not None else 'n/a'} "
                    f"penantang_cancel_rata2={('%.2f' % (sum(cv) / len(cv))) if cv else 'n/a'} "
                    f"risk_rata2={('%.2f' % (sum(rk) / len(rk))) if rk else 'n/a'}")

    def prompt(m):
        return ("RINGKASAN ARGUMEN PER PAIR:\n" + "\n".join(ring) +
                f"\nkonteks pasar skor={s2.get('context_score')}\n\nFOKUSMU: {m['desc']}.")
    res = await _stage_calls(session, sem, JURI, prompt, SYSTEM_JURI, T_JURI, quorum=1, grace=G_JURI,
                              stage="juri", ringkas=_msg_juri, valid=lambda r: bool(_daftar_pair_json(_json_dari_teks(r["response"]))))
    skor: dict[str, list[float]] = {p: [] for p in cand_pairs}
    per_model: dict[str, dict[str, float]] = {}
    resp = 0
    for r in res:
        if not r.get("ok"):
            continue
        items = _daftar_pair_json(_json_dari_teks(r["response"]))
        if not items:
            r["ok"], r["error"] = False, "bukan JSON/pairs"
            continue
        resp += 1
        for it in items:
            pair = str(it.get("pair"))
            b = _num(it.get("buy_score"))
            if pair in skor and b is not None:
                skor[pair].append(max(0.0, min(100.0, b)))
                per_model.setdefault(r["model"], {})[pair] = round(max(0.0, min(100.0, b)), 1)
    jury = {p: round(sum(v) / len(v), 1) for p, v in skor.items() if v}
    return {"jury": jury, "per_model": per_model, "responders": resp, "summary": _ringkas_stage(res, resp),
            "results": res}


def _stage5_python(cand_pairs: list[str], s1: dict, s3: dict, s4: dict | None) -> dict:
    """Pengganti juri (v3.1): skor beli 0-100 dari rubrik Python — analis, (1 - cancel penantang), (1 - risk), dan fakta teknikal terhitung.
    Juri LLM dihapus karena skornya hanya menyalin analis dan berkorelasi negatif dengan hasil."""
    fk = _FAKTA.get() or {}
    jury: dict[str, float] = {}
    for p in cand_pairs:
        a = _rata_skor(s1, p)
        if a is None:
            continue
        cv = [v["cancel"] for v in (s3 or {"votes": {}})["votes"].get(p, [])]
        rk = [x["risk"] for x in ((s4 or {"reviews": {}})["reviews"].get(p, [])) if x.get("risk") is not None]
        f = fk.get(p) or {}
        nb, nd = len(f.get("batal", [])), len(f.get("dukung", []))
        fs = nd / (nd + nb) if (nd + nb) else 0.5
        # 19 Okt 2026 (kartu skor): skill SEMUA analis negatif di 4j/24j/72j (skor tinggi -> harga berbalik; cocok aturan #13 "jangan mengejar"),
        # penantang ~0..+0,1 -> bobot analis 0,40 -> 0,15, penantang 0,20 -> 0,25, fakta Python (sadar arah + skenario) 0,25 -> 0,45. Atur lewat JURI_BOBOT_*.
        _ba, _bp, _br, _bf = (_envf("JURI_BOBOT_ANALIS", 0.15), _envf("JURI_BOBOT_PENANTANG", 0.25), _envf("JURI_BOBOT_RISK", 0.15), _envf("JURI_BOBOT_FAKTA", 0.45))
        _bt = (_ba + _bp + _br + _bf) or 1.0
        skor = (_ba * a + _bp * (1.0 - (sum(cv) / len(cv) if cv else 0.5)) + _br * (1.0 - (sum(rk) / len(rk) if rk else 0.5)) + _bf * fs) / _bt
        jury[p] = round(max(0.0, min(100.0, skor * 100.0)), 1)
    return {"jury": jury, "per_model": {}, "responders": 1, "summary": {"models": 1, "dikirim": 1, "latency_ms": 0}, "results": []}


SYSTEM_KEUANGAN = ("Kamu bagian KEUANGAN perusahaan trading. Biaya round trip (fee + slippage + pajak bila ada) sudah dihitung Python per kandidat (lihat cost_R dan breakeven_move_pct di baris BIAYA); "
                   "angka biaya dan net_rr sudah dihitung Python — JANGAN dihitung ulang atau diubah. Tugasmu menilai apakah target_pct REALISTIS tercapai dalam horizon GAYA kandidat itu (lihat GAYA=... di baris BIAYA: intraday = jam, swing pendek = 2 jam-3 hari, swing panjang = hingga 7 hari) "
                   "dari data (tren 4H, ADX, struktur/resistance, volume, sentimen, berita). Target dari 'atr' lebih diragukan daripada dari 'resistance'. "
                   "Bila ragu apakah gerakan cukup besar untuk menutup biaya, veto_cost=true dan alasan diawali 'COST:'. "
                   'Balas HANYA JSON: {"pairs":[{"pair":"X/USDT","target_realistis":0.0-1.0,"veto_cost":false,"reason":"..."}]}')


async def _stage_keuangan(session, sem, pairs: list[str], biaya: dict[str, dict], cand_text: str, s1: dict | None) -> dict:
    """Direktur Keuangan + Komite Target menilai realisme target tiap kandidat yang lolos panel."""
    baris = []
    for p in pairs:
        b = biaya.get(p) or {}
        if b.get("net_rr") is None:
            continue
        a = _rata_skor(s1, p) if s1 else None
        baris.append(f"- {p}: sl_pct={b['sl_pct']} target_pct={b['target_pct']} ({b['target_source']}) cost_R={b['cost_R']} gross_R={b['gross_R']} "
                     f"net_rr={b['net_rr']} breakeven_move_pct={b['breakeven_move_pct']} skor_analis={('%.2f' % a) if a is not None else 'n/a'}")
    if not baris or not KEUANGAN:
        return {"fin": {}, "responders": 0, "summary": {"models": 0, "dikirim": 0, "latency_ms": 0}, "results": []}

    def prompt(m):
        return ("KANDIDAT DENGAN ANGKA BIAYA (dari Python):\n" + "\n".join(baris) + f"\n\nDATA MENTAH:\n{cand_text}\n\nPERANMU: {m['desc']}.\n{_ATURAN_DATA}")
    res = await _stage_calls(session, sem, KEUANGAN, prompt, SYSTEM_KEUANGAN, T_RISK, quorum=1, grace=G_RISK, stage="keuangan",
                             valid=lambda r: bool(_daftar_pair_json(_json_dari_teks(r["response"]))))
    fin: dict[str, dict] = {}
    resp = 0
    for r in res:
        if not r.get("ok"):
            continue
        items = _daftar_pair_json(_json_dari_teks(r["response"]))
        if not items:
            r["ok"], r["error"] = False, "bukan JSON/pairs"
            continue
        resp += 1
        for it in items:
            pair = str(it.get("pair"))
            if pair not in biaya:
                continue
            d = fin.setdefault(pair, {"realistis": [], "veto": [], "alasan": []})
            t = _num(it.get("target_realistis"))
            if t is not None:
                d["realistis"].append(max(0.0, min(1.0, t)))
            if it.get("veto_cost") is True or str(it.get("veto_cost")).lower() == "true":
                d["veto"].append(r.get("role") or r["model"])
            d["alasan"].append(f"{r.get('role') or r['model']}: {str(it.get('reason', ''))[:110]}")
    return {"fin": fin, "responders": resp, "summary": _ringkas_stage(res, resp), "results": res}


def _status_bendahara(equity: float, positions: list[dict], risk: dict) -> dict:
    """Status keuangan (Python): hijau / kuning / merah dari drawdown harian, rugi beruntun, dan keterisian slot."""
    dd = abs(_num(risk.get("daily_dd_pct"), 0) or 0)
    cl = int(_num(risk.get("consec_losses"), 0) or 0)
    n = len(positions or [])
    status = "merah" if (dd >= 3.0 or cl >= 4) else ("kuning" if (dd >= 1.5 or cl >= 2 or n >= MAX_OPEN_POSITIONS) else "hijau")
    biaya_hari = ""
    try:
        from core.brain import v2_keuangan as _vk
        lap = _vk.laporan_ringkas()
        if lap.get("n_trade_bertanda"):
            biaya_hari = f"; biaya trade bertanda hari ini {lap['biaya_pct_ekuitas']:.2f}% ekuitas (pajak ${lap['pajak']:.2f}, fee ${lap['fee']:.2f}, slippage ${lap['slippage']:.2f})"
    except Exception:                                              # noqa: BLE001
        pass
    return {"status": status, "teks": f"ekuitas ${equity:,.0f}; {n}/{MAX_OPEN_POSITIONS} posisi; drawdown harian {dd:.2f}%; rugi beruntun {cl}{biaya_hari}"}


async def _bendahara(session, sem, equity: float, positions: list[dict], risk: dict) -> dict:
    st = _status_bendahara(equity, positions, risk)
    if not BENDAHARA:
        return st
    live.event("keuangan", BENDAHARA["name"], "working")
    t0 = time.time()
    r = await _call_cloud(session, sem, BENDAHARA["name"],
                          f"STATUS KEUANGAN (Python): {st['status'].upper()} — {st['teks']}.\nTulis SATU kalimat catatan Bendahara untuk Ketua (angka apa adanya, jangan mengubahnya, "
                          "usulkan jeda hanya bila status merah).", "Kamu Bendahara perusahaan trading. Jawab satu kalimat Indonesia, tanpa JSON.", 25)
    if r.get("ok"):
        st["catatan"] = " ".join(str(r.get("response", "")).split())[:240]
    ms = int((time.time() - t0) * 1000)
    live.event("keuangan", BENDAHARA["name"], "ok" if r.get("ok") else "gagal", ms=ms, teks=(st.get("catatan") or st["teks"])[:300])
    st["ms"], st["ok"] = ms, bool(r.get("ok"))
    return st


# Unit yang menganggur membantu saat slot penuh / gerbang risiko tutup: dua analis pasar menambah pendapat atas posisi.
BANTUAN_ANALIS = [ANALIS_PASAR[0], ANALIS_PASAR[3]] if len(ANALIS_PASAR) > 3 else [ANALIS_PASAR[-1]]   # lama: deepseek-v4-pro, mistral-large-3


async def _panel_posisi(session, sem, positions: list[dict], pasar: str, riwayat: str = "", bantu: bool = False) -> dict:
    """Jalur EXIT/HOLD: 2 model cepat + 1 penantang + 1 risk reviewer, paralel."""
    teks = "\n".join(_baris_posisi(p) for p in positions)
    base = f"{pasar}\n\nPOSISI TERBUKA:\n{teks}\n{riwayat}\n{_ATURAN_DATA}"
    tasks: list[tuple[str, Any]] = [
        ("a", _stage_calls(session, sem, PANEL_POSISI_ANALIS, lambda m: base + f"\nPERANMU: {m['desc']}.", SYSTEM_POSISI, T_POSISI, quorum=1, grace=G_POSISI,
                           stage="panel_posisi", ringkas=_msg_posisi, valid=lambda r: bool(_daftar_pair_json(_json_dari_teks(r["response"]))))),
        ("c", _stage_calls(session, sem, [PANEL_POSISI_PENANTANG], lambda m: base + "\nCari bukti tesis batal.",
                           SYSTEM_POSISI_PENANTANG, T_POSISI, stage="panel_posisi", ringkas=_msg_posisi, valid=lambda r: bool(_daftar_pair_json(_json_dari_teks(r["response"]))))),
    ]
    if PANEL_POSISI_RISK:                                          # susunan v3.1: tanpa risk reviewer di jalur hold
        tasks.append(("k", _stage_calls(session, sem, [PANEL_POSISI_RISK], lambda m: base + "\nNilai kedekatan ke stop.",
                                        SYSTEM_POSISI_RISK, T_POSISI, stage="panel_posisi", ringkas=_msg_posisi, valid=lambda r: bool(_daftar_pair_json(_json_dari_teks(r["response"]))))))
    try:                                                           # bayangan: LLM lokal (PC Lucky) ikut menilai posisi; TIDAK memengaruhi keputusan, hanya diukur kecocokannya dengan panel cloud
        from core.brain import llm_lucky as _lkp
        if STRUKTUR == "v31" and _lkp.siap() and not _lokal() and os.environ.get("LOKAL_BAYANGAN_POSISI", "on").strip().lower() != "off":
            _lp = dict(LOKAL_ANALIS, role="lokal_posisi", desc="Panel posisi lokal (bayangan): apakah tesis awal masih berlaku — HOLD atau EXIT")
            tasks.append(("l", _stage_calls(session, sem, [_lp], lambda m: base + f"\nPERANMU: {m['desc']}.", SYSTEM_POSISI, T_POSISI, quorum=None, grace=G_POSISI,
                                            stage="panel_posisi", ringkas=_msg_posisi, valid=lambda r: bool(_daftar_pair_json(_json_dari_teks(r["response"]))))))
    except Exception:                                              # noqa: BLE001
        pass
    if bantu:
        tasks.append(("b", _stage_calls(session, sem, BANTUAN_ANALIS, lambda m: base + f"\nKamu membantu unit posisi (unitmu sedang tidak sibuk). PERANMU: {m['desc']}.",
                                        SYSTEM_POSISI, T_POSISI, quorum=1, grace=G_POSISI, stage="analis_pasar", ringkas=_msg_posisi, valid=lambda r: bool(_daftar_pair_json(_json_dari_teks(r["response"]))))))
    if _lokal():                                                   # model lokal tunggal: cukup 1 analis posisi; Ketua yang memutuskan (hold lebih cepat)
        for nm_, t_ in tasks:
            if nm_ in ("c", "k"):
                t_.close()                                         # coroutine penantang & risk tidak dijalankan
        tasks = [t for t in tasks if t[0] in ("a", "b")]
    hasil_d = dict(zip([t[0] for t in tasks], await asyncio.gather(*[t[1] for t in tasks])))
    a, c, k = hasil_d.get("a", []), hasil_d.get("c", []), hasil_d.get("k", [])
    lokal_res = hasil_d.get("l", [])
    lokal_hint: dict[str, str] = {}
    for r_ in lokal_res:
        if r_.get("ok"):
            for it_ in _daftar_pair_json(_json_dari_teks(r_["response"])):
                if it_.get("pair"):
                    lokal_hint[str(it_["pair"])] = str(it_.get("hint", ""))[:8].upper()
    if bantu:
        for r_ in hasil_d.get("b", []):
            r_["stage_home"] = "analis_pasar"                      # dicatat sebagai kinerja unit asalnya
        a = a + hasil_d.get("b", [])
    per_pair: dict[str, dict] = {p.get("pair"): {"hint": [], "invalid": [], "near_sl": []} for p in positions}
    resp = 0
    for r in a:
        if r.get("ok"):
            items = _daftar_pair_json(_json_dari_teks(r["response"]))
            if items:
                resp += 1
            for it in items:
                if it.get("pair") in per_pair:
                    per_pair[it["pair"]]["hint"].append(
                        f"{r['model']}: {str(it.get('hint', ''))[:8]} tesis_valid={it.get('thesis_valid')} "
                        f"({str(it.get('reason', ''))[:90]})")
    for r in c:
        if r.get("ok"):
            for it in _daftar_pair_json(_json_dari_teks(r["response"])):
                if it.get("pair") in per_pair and it.get("invalidated"):
                    per_pair[it["pair"]]["invalid"].append(str(it.get("reason", ""))[:110])
            resp += 1
    for r in k:
        if r.get("ok"):
            for it in _daftar_pair_json(_json_dari_teks(r["response"])):
                if it.get("pair") in per_pair and it.get("near_sl"):
                    per_pair[it["pair"]]["near_sl"].append(str(it.get("risk_note", ""))[:110])
            resp += 1
    allr = a + c + k
    return {"per_pair": per_pair, "summary": _ringkas_stage(allr, resp), "results": allr, "bantu": bool(bantu), "lokal": lokal_hint, "lokal_results": lokal_res}


# ════════════════════════════════════════════════════════
# AUDITOR
# ════════════════════════════════════════════════════════

def audit_deterministik(decision: dict, *, cover: set[str], veto: dict, blok_risk: dict, jury: dict,
                        open_pairs: set[str], n_open: int, entry_diizinkan: bool) -> tuple[dict, list[dict]]:
    """Auditor Python: buang entry/exit yang melanggar aturan. Mengembalikan (keputusan, daftar_dibuang)."""
    dibuang: list[dict] = []
    entries_ok = []
    slot_kosong = max(0, MAX_OPEN_POSITIONS - n_open)
    for e in decision.get("entries", []) or []:
        pair = str(e.get("pair", ""))
        alasan = None
        conf = _num(e.get("confidence"), 0.0) or 0.0
        if not entry_diizinkan:
            alasan = "entry tidak diizinkan (panel kurang responden / gerbang risiko)"
        elif pair not in cover:
            alasan = "pair bukan kandidat yang dinilai panel"
        elif pair in veto:
            alasan = "diveto penantang"
        elif pair in blok_risk:
            alasan = "diblokir kedua risk reviewer"
        elif pair in open_pairs:
            alasan = "pair sudah dipegang"
        elif e.get("approve") is False:
            alasan = "approve=false"
        elif conf < MIN_CONFIDENCE:
            alasan = f"keyakinan {conf:.2f} < {MIN_CONFIDENCE}"
        elif pair in jury and jury[pair] < _ambang_juri_entry(e) and (e.get("belajar") or e.get("pola_pemenang") or e.get("mufakat")):   # 5 Nov 2026 (Pemilik): untuk putusan Ketua, skor juri hanya informasi; jalur Python/tim tetap memakai ambangnya
            alasan = f"skor juri {jury[pair]:.0f} < {_ambang_juri_entry(e):.0f}"   # trade belajar / pola pemenang memakai ambangnya sendiri
        elif len(entries_ok) >= slot_kosong:
            alasan = "slot penuh"
        if alasan:
            dibuang.append({"jenis": "entry", "pair": pair, "alasan": alasan})
        else:
            if pair in jury and jury[pair] < _ambang_juri_entry(e):
                log.info("[ORCH_V2] skor juri %s %.0f di bawah %.0f, putusan Ketua tetap berlaku", pair, jury[pair], _ambang_juri_entry(e))
            entries_ok.append(e)
    exits_ok = []
    for x in decision.get("exits", []) or []:
        pair = str(x.get("pair", ""))
        if pair in open_pairs:
            exits_ok.append(x)
        else:
            dibuang.append({"jenis": "exit", "pair": pair, "alasan": "bukan posisi terbuka"})
    out = dict(decision)
    out["entries"], out["exits"] = entries_ok, exits_ok
    return out, dibuang


def _auditor_membatalkan() -> bool:
    """AUDITOR_BISA_MEMBATALKAN=on mengembalikan perilaku lama (auditor bisa membuang semua entry Ketua)."""
    return os.environ.get("AUDITOR_BISA_MEMBATALKAN", "off").strip().lower() in ("on", "1", "true")


async def _audit_lokal(session, decision: dict, cand_text: str) -> dict:
    """Auditor + Pengawas lokal (hanya bila ada entry). Mengembalikan {'tolak': bool, 'hasil': [...]}."""
    ent = [{"pair": e.get("pair"), "confidence": e.get("confidence"), "reason": str(e.get("reason", ""))[:200]}
           for e in decision.get("entries", [])]
    prompt = (f"KEPUTUSAN: {json.dumps(ent, ensure_ascii=False)}\n\nDATA MENTAH:\n{cand_text[:1800]}\n\n"
              "Apakah keputusan konsisten dengan data? Jawab JSON.")
    live.event("auditor", AUDITOR["name"], "working")
    live.event("auditor", PENGAWAS["name"], "working")
    res = await asyncio.gather(
        _call_pemeriksa(session, AUDITOR, prompt, SYSTEM_AUDIT, 40),
        _call_pemeriksa(session, PENGAWAS, prompt + " Fokus: anomali drastis atau overtrading.", SYSTEM_AUDIT, 40),
    )
    for r_ in res:
        p_ = _json_dari_teks(r_.get("response", "")) if r_.get("ok") else None
        live.event("auditor", r_["model"], "ok" if r_.get("ok") else "gagal", ms=r_.get("latency_ms"),
                   teks=(("LOLOS" if p_.get("pass") else "DITOLAK") + " — "
                         + ("; ".join(str(x)[:80] for x in (p_.get("issues") or [])[:2])
                            or ("keputusan Ketua konsisten dengan data, tidak ada masalah ditemukan" if p_.get("pass") else "tanpa alasan dari auditor"))) if isinstance(p_, dict)
                   else str(r_.get("error", ""))[:100])
    hasil, tolak_votes, parsed = [], 0, 0
    for r in res:
        p = _json_dari_teks(r.get("response", "")) if r.get("ok") else None
        if isinstance(p, dict) and "pass" in p:
            parsed += 1
            if p.get("pass") is False:
                tolak_votes += 1
            hasil.append({"model": r["model"], "pass": bool(p.get("pass")), "via": r.get("via") or "",
                          "issues": [str(x)[:100] for x in (p.get("issues") or [])[:2]]})
        else:
            hasil.append({"model": r["model"], "pass": None, "via": r.get("via") or "", "error": r.get("error", "tidak ada jawaban")})
    # tolak hanya bila SEMUA responden yang menjawab menolak (7B lokal mudah salah; jangan jadi penghalang tunggal)
    return {"tolak": parsed > 0 and tolak_votes == parsed, "responden": parsed, "hasil": hasil,
            "summary": {"models": parsed, "dikirim": 2, "latency_ms": max(r.get("latency_ms", 0) for r in res)}}


# ════════════════════════════════════════════════════════
# ORKESTRASI
# ════════════════════════════════════════════════════════

def _panel_ctx_teks(cand_pairs, s1, s2, s3, s4, s5, veto, blok_risk, posisi, panel_ok, biaya=None, fin=None, bendahara=None) -> str:
    L = ["\nPANEL MULTI-MODEL (Orchestrator V2) — masukan penasihat; keputusan akhir TETAP mengikuti aturan di atas:"]
    if not panel_ok:
        L.append("- PANEL ENTRY TIDAK LENGKAP pada siklus ini: nilai kandidat dari datanya sendiri, tanpa pendapat tim."
                 if _ketua_penuh() else "- PANEL ENTRY TIDAK LENGKAP pada siklus ini: JANGAN usulkan entry baru; putuskan hanya exit/hold.")
    else:
        L.append("KANDIDAT ENTRY (hanya pair di daftar ini yang boleh diusulkan):")
        for p in cand_pairs:
            a = _rata_skor(s1, p)
            cv = [v["cancel"] for v in s3["votes"].get(p, [])]
            rk = [x["risk"] for x in s4["reviews"].get(p, []) if x.get("risk") is not None] if s4 else []
            status = "VETO — JANGAN entry" if p in veto else ("DIBLOKIR risk — JANGAN entry" if p in blok_risk else "boleh")
            L.append(f"- {p}: analis={('%.2f' % a) if a is not None else 'n/a'} "
                     f"penantang_cancel={('%.2f' % (sum(cv) / len(cv))) if cv else 'n/a'} "
                     f"risk={('%.2f' % (sum(rk) / len(rk))) if rk else 'n/a'} "
                     f"juri_beli={s5['jury'].get(p, 'n/a') if s5 else 'n/a'} -> {status}")
            b = (biaya or {}).get(p)
            if b and b.get("net_rr") is not None:
                L.append("    " + _cg.baris_llm(b) + ("" if b.get("lolos") else "  [GERBANG BIAYA: net_rr di bawah ambang — pertimbangkan VETO 'COST:']"))
            f_ = (fin or {}).get(p)
            if f_:
                re_ = sum(f_["realistis"]) / len(f_["realistis"]) if f_["realistis"] else None
                L.append(f"    KEUANGAN: target_realistis={('%.2f' % re_) if re_ is not None else 'n/a'}" + (f" VETO-BIAYA oleh {', '.join(f_['veto'])}" if f_["veto"] else "") + f" | {'; '.join(f_['alasan'])[:220]}")
            if p in veto:
                L.append(f"    alasan veto: {'; '.join(veto[p]['alasan'])[:200]}")
        if s2 and s2.get("context_score") is not None:
            L.append(f"- konteks pasar: skor={s2['context_score']:.2f} risiko={[e for c in s2['contexts'] for e in c['risk_events']][:3]}")
    if bendahara:
        L.append(f"BENDAHARA: status {bendahara['status'].upper()} — {bendahara['teks']}" + (f" | {bendahara['catatan']}" if bendahara.get("catatan") else ""))
    if posisi:
        L.append("PANEL POSISI TERBUKA:")
        for pair, d in posisi["per_pair"].items():
            bits = []
            if d["hint"]:
                bits.append(" | ".join(d["hint"][:2]))
            if d["invalid"]:
                bits.append("PENANTANG: tesis batal — " + d["invalid"][0])
            if d["near_sl"]:
                bits.append("RISK: " + d["near_sl"][0])
            if bits:
                L.append(f"- {pair}: " + " ; ".join(bits))
    return "\n".join(L) + "\n"


def _sisa_panel(t0: float, cand: list) -> float | None:
    """Sisa waktu panel entry saat Ketua penuh; None = tanpa batas. Panel hanya masukan, jadi data Ketua tidak boleh basi menunggu karyawan."""
    batas = _envf("PANEL_BATAS_S", 300)
    if not cand or batas <= 0 or not _ketua_penuh():
        return None
    return max(1.0, batas - (time.time() - t0))


async def _gather_berbatas(tugas: list, sisa: float | None) -> list:
    """Seperti gather(return_exceptions=True); tugas yang lewat batas dibatalkan dan hasilnya TimeoutError, yang sudah selesai tetap dipakai."""
    if sisa is None:
        return await asyncio.gather(*tugas, return_exceptions=True)
    ts = [asyncio.ensure_future(t) for t in tugas]
    _, belum = await asyncio.wait(ts, timeout=sisa)
    for t in belum:
        t.cancel()
    if belum:
        await asyncio.gather(*belum, return_exceptions=True)
    out = []
    for t in ts:
        if t in belum or t.cancelled():
            out.append(TimeoutError("batas waktu panel"))
        else:
            out.append(t.exception() or t.result())
    return out


async def _jalankan(context: dict, shortlist: list[dict], sentiment: dict, risk: dict, positions: list[dict],
                    equity: float, entry_diizinkan: bool, riwayat_posisi: str = "", bantu: bool = False,
                    posisi_semua: list[dict] | None = None) -> dict:
    import aiohttp
    t0 = time.time()
    sem = asyncio.Semaphore(CONCURRENCY)
    cand = shortlist[:MAX_CAND] if entry_diizinkan else []
    biaya: dict[str, dict] = {}
    if cand and _cpf.aktif():                                          # v3.1: biaya per kandidat (Python) — shadow: hanya mencatat; enforce: tolak yang net_rr < ambang
        try:
            def _ambil_4h(pair):
                from data import fetch_ohlcv as _fo
                return _fo(pair, "4h", limit=max(80, _cpf.cfg()["lookback_4h"] + 10))
            cand, biaya = await asyncio.get_running_loop().run_in_executor(
                None, lambda: _cg.saring(cand, lambda s_: _rencana_python(s_, equity).get("sl_pct") or 3.0, _ambil_4h))
        except Exception:                                              # noqa: BLE001
            log.warning("[ORCH_V2] gerbang biaya gagal (kandidat tetap lewat)", exc_info=True)
            biaya = {}
    _dibuang_ab, _cat_ab = [], {}
    try:                                                               # ATURAN YANG DIPELAJARI (Ketua/pengalaman): veto/catatan/gaya dari fitur kandidat
        from core.brain import aturan_belajar as _ab
        _cand_semua = list(cand)
        cand, _dibuang_ab, _cat_ab = _ab.terapkan_kandidat(cand, biaya)
        if _ketua_penuh():                                          # aturan yang dipelajari menjadi catatan untuk Ketua, bukan pemblokir
            cand = _cand_semua
            for _d in _dibuang_ab:
                _cat_ab.setdefault(str(_d["pair"]), []).append("aturan menyarankan tolak: " + str(_d["alasan"]))
            _dibuang_ab = []
        for _d in _dibuang_ab:
            log.info("[ATURAN] VETO %s oleh %s", _d["pair"], _d["alasan"])
    except Exception:                                              # noqa: BLE001
        log.warning("[ATURAN] penerapan gagal (kandidat tetap lewat)", exc_info=True)
    cand_pairs = [str(s.get("pair", "")) for s in cand]
    _WAJIB_PAIRS.set(list(cand_pairs))
    try:                                                               # data derivatif Bybit (funding, OI, rasio akun) — paralel, cache 15 menit
        from core.exchange import bybit_derivatif as _bdv
        _dv = _bdv.siapkan(cand_pairs)
        for s in cand:
            if str(s.get("pair")) in _dv:
                s["derivatif"] = _dv[str(s.get("pair"))]
    except Exception:                                                  # noqa: BLE001
        log.debug("[DERIVATIF] gagal", exc_info=True)
    try:
        _FAKTA.set({str(s.get("pair")): _fakta_pair(s, risk) for s in cand})
    except Exception:                                                  # noqa: BLE001
        _FAKTA.set({})
    cand_text = "\n".join(_baris_kandidat(s, risk) + (("\n    " + _cg.baris_llm(biaya.get(str(s.get("pair"))))) if biaya.get(str(s.get("pair")), {}).get("net_rr") is not None else "")
                          for s in cand)
    try:
        from core.brain import arah_pasar as _apv
        _apr = _apv.terakhir()
        if _apr:
            cand_text = (_apr["teks"] + ". PANDUAN (Pemilik): ini hanya KONTEKS. Arah long/short ditentukan oleh bukti MASING-MASING pair (baris SKENARIO); "
                         "pair bisa naik saat pasar turun dan sebaliknya. Jangan menolak atau memilih kandidat hanya karena kondisi pasar keseluruhan.\n") + cand_text
    except Exception:                                                  # noqa: BLE001
        pass
    if any(s.get("skenario_teks") for s in cand):
        cand_text = ("CATATAN SKENARIO: RSI TIDAK menentukan arah (RSI tinggi bisa tren berlanjut atau puncak; RSI rendah bisa pantulan atau jatuh terus). Tiap kandidat punya baris SKENARIO "
                     "(LONG_LANJUT/LONG_PANTUL/SHORT_LANJUT/SHORT_BALIK/TIDAK_JELAS) berisi bukti dan kontra-bukti dari ADX/DI, volume candle selesai, struktur swing, divergensi RSI, sumbu candle, "
                     "jarak EMA. Nilai kekuatan skenario itu; bila kontra-bukti banyak atau TIDAK_JELAS beri skor rendah. Long dan short sama sahnya.\n") + cand_text
    if any(biaya.get(str(s.get("pair")), {}).get("gaya") for s in cand):
        cand_text = ("CATATAN GAYA: tiap kandidat punya GAYA trading adaptif (INTRADAY hold jam / SWING_PENDEK 2 jam-3 hari / SWING_PANJANG 4 jam-7 hari) yang dipilih Python dari kondisi 4H pair itu "
                     "(ADX, keselarasan EMA dengan arah, efisiensi gerak, volatilitas). Nilai peluang untuk HORIZON gaya itu: swing panjang hanya bila tren searah bersih; intraday berarti keluar cepat.\n") + cand_text
    if any(str(s.get("arah") or "").lower() == "short" for s in cand):
        cand_text = ("CATATAN ARAH: kandidat bertanda ARAH=SHORT adalah peluang JUAL (short): nilai seberapa kuat harga akan TURUN; skor tinggi = peluang turun kuat; "
                     "SL di ATAS harga, target di BAWAH. Kandidat tanpa tanda = LONG (beli). Penantang: cari alasan KUAT membatalkan short (mis. harga sudah jatuh jauh, "
                     "risiko pantulan/squeeze, volume jual habis).\n") + cand_text
    if _cat_ab:
        cand_text += "\n" + "\n".join(f"CATATAN ATURAN {p_}: " + "; ".join(v_) for p_, v_ in _cat_ab.items())
    pasar = _blok_pasar(context, sentiment)
    trace: dict[str, Any] = {"stages": {}, "per_model": [], "veto_pairs": {}, "jury": {}, "covered": cand_pairs, "aturan_veto": _dibuang_ab,
                             "audit_dropped": [], "audit_pass": True}

    def catat(key, results, summary):
        trace["stages"][key] = summary
        for r in results:
            trace["per_model"].append({"stage": r.get("stage_home", key), "model": r.get("model"), "ok": bool(r.get("ok")),
                                       "ms": r.get("latency_ms"), "error": r.get("error", ""), "via": r.get("via") or "",
                                       "cuplikan": (str(r.get("response", ""))[:160] if not r.get("ok") and r.get("response") else "")})

    s1 = s2 = s3 = s4 = s5 = s6 = sb1 = sb3 = bendahara = posisi = None
    veto, blok_risk = {}, {}
    panel_ok = False
    async with aiohttp.ClientSession() as session:
        # Fase A: analis pasar + konteks + panel posisi — saling bebas, jalan bersamaan
        tugas = []
        if cand:
            tugas.append(("s1", _stage1(session, sem, cand_text, pasar, cand_pairs)))
            tugas.append(("s2", _stage2(session, sem, pasar, cand_text)))
        if positions:
            tugas.append(("pp", _panel_posisi(session, sem, positions, pasar, riwayat_posisi, bantu)))
        global _SIKLUS_ENTRY
        bayangan_on = bool(cand) and STRUKTUR == "v31" and bool(CADANGAN)
        if bayangan_on:
            _SIKLUS_ENTRY += 1
            bayangan_on = (_SIKLUS_ENTRY % 4 == 0)
        t_loc, t_loc0 = None, time.time()
        try:
            n_loc = int(_envf("LOKAL_BAYANGAN_EVERY", 0))
            if cand and STRUKTUR == "v31" and n_loc > 0 and _SIKLUS_ENTRY % n_loc == 0 and not _lokal():
                from core.brain import llm_gate as _lg
                from core.brain import llm_lucky as _lkb
                if _lkb.siap() or _lg.memori_aman():                   # LLM lokal ikut dinilai bayangan (paralel dengan pipeline): via Lucky bila siap, atau bila Mac lega
                    t_loc = asyncio.ensure_future(_stage1(session, sem, cand_text, pasar, cand_pairs, models=[LOKAL_ANALIS]))
        except Exception:                                              # noqa: BLE001
            t_loc = None
        if cand and BENDAHARA:
            tugas.append(("bd", _bendahara(session, sem, equity, positions if posisi_semua is None else posisi_semua, risk)))   # hitung semua posisi terbuka, bukan hanya yang dikirim ke panel
        if bayangan_on:                                                # staf cadangan dinilai bayangan tiap siklus entry ke-4 (tidak memengaruhi keputusan)
            bench_a = [m for m in CADANGAN if m.get("role") in ("tren_multi_tf", "order_book", "volume", "volatilitas", "btc_correlation", "momentum")]
            _gem_a = [m for m in bench_a if m.get("gemini") or m.get("nvidia")]   # analis Gemini & NVIDIA selalu ikut (kuota tersendiri)
            bench_a = [m for m in bench_a if not (m.get("gemini") or m.get("nvidia"))]
            if len(bench_a) > 2:                                    # 3 cadangan analis bergiliran, 2 per siklus bayangan
                r0 = (_SIKLUS_ENTRY // 4) % len(bench_a); bench_a = (bench_a[r0:] + bench_a[:r0])[:2]
            bench_a = bench_a + _gem_a
            if bench_a:
                tugas.append(("ba", _stage1(session, sem, cand_text, pasar, cand_pairs, models=bench_a)))
        hasil = await _gather_berbatas([t[1] for t in tugas], _sisa_panel(t0, cand))
        for (nm, _), h in zip(tugas, hasil):
            if isinstance(h, BaseException):
                log.error("[ORCH_V2] fase A %s gagal: %r", nm, h)
                continue
            if nm == "s1":
                s1 = h[0]
                catat("analis_pasar", h[1], s1["summary"])
            elif nm == "s2":
                s2 = h[0]
                catat("analis_konteks", h[1], s2["summary"])
            elif nm == "bd":
                bendahara = h
                trace["per_model"].append({"stage": "keuangan", "model": BENDAHARA["name"], "ok": bool(h.get("ok")), "ms": h.get("ms"), "error": "", "cuplikan": ""})
            elif nm == "ba":
                sb1 = h[0]
            else:
                posisi = h
                catat("panel_posisi", h["results"], h["summary"])

        # Fase B: entry
        try:
            async with asyncio.timeout(_sisa_panel(t0, cand)):
                if cand and s1 and s2 and s1["summary"]["models"] >= _min_resp(ANALIS_PASAR):
                    if sb1 is not None and CADANGAN:                          # bayangan penantang cadangan, paralel dengan penantang utama
                        bench_p = [m for m in CADANGAN if m.get("role") in ("fake_breakout", "data_conflicts", "liquidity_risk")][:2]
                        if bench_p:
                            s3, sb3 = await asyncio.gather(_stage3(session, sem, cand_pairs, cand_text, s1, s2),
                                                           _stage3(session, sem, cand_pairs, cand_text, s1, s2, models=bench_p))
                        else:
                            s3 = await _stage3(session, sem, cand_pairs, cand_text, s1, s2)
                    else:
                        s3 = await _stage3(session, sem, cand_pairs, cand_text, s1, s2)
                    catat("penantang", s3["results"], s3["summary"])
                    if s3["responders"] >= _min_resp(PENANTANG):
                        veto = s3["veto"]
                        bukan_veto = [p for p in cand_pairs if p not in veto]
                        # pair tanpa skor analis tidak dinilai lebih lanjut
                        bukan_veto = [p for p in bukan_veto if _rata_skor(s1, p) is not None]
                        if bukan_veto:
                            rencana = [_rencana_python(s, equity) for s in cand if str(s.get("pair")) in bukan_veto]
                            if KEUANGAN and biaya:                           # Direktur Keuangan + Komite Target paralel dengan risk reviewer
                                s4, s6 = await asyncio.gather(_stage4(session, sem, rencana, cand_text, equity),
                                                              _stage_keuangan(session, sem, bukan_veto, biaya, cand_text, s1))
                                catat("keuangan", s6["results"], s6["summary"])
                            else:
                                s4 = await _stage4(session, sem, rencana, cand_text, equity)
                            catat("risk_reviewer", s4["results"], s4["summary"])
                            blok_risk = s4["block"] if s4["responders"] >= 1 else {}
                            if JURI:
                                s5 = await _stage5(session, sem, bukan_veto, s1, s2, s3, s4)
                                catat("juri", s5["results"], s5["summary"])
                            else:                                            # v3.1: rubrik Python menggantikan juri LLM
                                s5 = _stage5_python(bukan_veto, s1, s3, s4)
                            try:                                             # 21 Okt 2026: kualitas entry RELATIF (gerak 24j + RSI + gaya, uji luar sampel)
                                from core.brain import bukti_setup as _bsq
                                _cmap = {str(c_.get("pair")): c_ for c_ in cand}
                                _kual = {}
                                for p_ in list((s5 or {}).get("jury", {}) or {}):
                                    from core.brain import aturan_belajar as _abq   # 22 Okt 2026: fitur sama persis dengan sampel latih
                                    _fk = _abq.fitur_kandidat(_cmap.get(p_, {}), biaya.get(p_) or {})
                                    _adj = _bsq.penyesuaian_kualitas(_fk, (biaya.get(p_) or {}).get("gaya"))
                                    if _adj:
                                        s5["jury"][p_] = round(max(0.0, min(100.0, s5["jury"][p_] + _adj)), 1)
                                        _kual[p_] = _adj
                                try:                                         # 27 Okt 2026: pergantian arah (bukti 24 jam terbaru) -> poin juri kandidat searah
                                    from core.brain import pergantian_arah as _pga
                                    _pgp = {}
                                    for p_ in list((s5 or {}).get("jury", {}) or {}):
                                        _pp = _pga.poin_juri(str(_cmap.get(p_, {}).get("arah") or "long"))
                                        if _pp:
                                            s5["jury"][p_] = round(max(0.0, min(100.0, s5["jury"][p_] + _pp)), 1)
                                            _pgp[p_] = _pp
                                    if _pgp:
                                        trace["pergantian_arah"] = {"poin": _pgp, "status": _pga.status()}
                                        log.info("[PERGANTIAN_ARAH] %s | +poin juri: %s", _pga.status().get("teks", "")[:160], ", ".join(f"{k} {v:+.0f}" for k, v in _pgp.items()))
                                except Exception:                            # noqa: BLE001
                                    log.debug("[PERGANTIAN_ARAH] dilewati", exc_info=True)
                                if _kual:
                                    trace["kualitas_entry"] = _kual
                                    log.info("[KUALITAS_ENTRY] penyesuaian juri: %s", ", ".join(f"{k} {v:+.1f}" for k, v in _kual.items()))
                            except Exception:                                # noqa: BLE001
                                log.debug("[KUALITAS_ENTRY] dilewati", exc_info=True)
                            try:                                             # 21 Okt 2026: MESIN WAKTU — prediksi DICATAT saja (tanpa bobot, tanpa prompt) untuk uji maju
                                if os.environ.get("MESIN_WAKTU_CATAT", "on").strip().lower() != "off":
                                    from core.historis import mesin_waktu as _mw
                                    _cmw = {str(c_.get("pair")): c_ for c_ in cand}
                                    _rec = []
                                    for p_ in list((s5 or {}).get("jury", {}) or {}):
                                        _b = biaya.get(p_) or {}
                                        if not _b.get("sl_pct") or not _b.get("target_pct"):
                                            continue
                                        _ar = "short" if str((_cmw.get(p_) or {}).get("arah") or "").lower() == "short" else "long"
                                        _pr = _mw.untuk_kandidat(p_, _ar, float(_b["sl_pct"]), float(_b["target_pct"]))
                                        if _pr:
                                            _rec.append({"ts": time.time(), "pair": p_, "arah": _ar, "sl_pct": _b["sl_pct"], "target_pct": _b["target_pct"],
                                                         "juri": s5["jury"].get(p_), "p_tp": _pr["p_tp"], "p_sl": _pr["p_sl"], "harapan": _pr["harapan"], "n": _pr["n"]})
                                    if _rec:
                                        from pathlib import Path as _P
                                        _f = _P(__file__).resolve().parents[2] / "data" / "analytics" / "mesin_waktu_log.jsonl"
                                        with _f.open("a", encoding="utf-8") as _fh:
                                            for _r in _rec:
                                                _fh.write(json.dumps(_r) + "\n")
                            except Exception:                                # noqa: BLE001
                                log.debug("[MESIN_WAKTU] catat dilewati", exc_info=True)
                            if s6 and os.environ.get("COST_FINANCE_MODE", "advisory").strip().lower() == "enforce":
                                for p_, d_ in s6["fin"].items():             # veto biaya Keuangan ditegakkan (diperlakukan seperti blokir risk)
                                    if d_["veto"]:
                                        blok_risk = dict(blok_risk, **{p_: ["COST: " + "; ".join(d_["alasan"])[:200]]})
                        panel_ok = bool(s4 and s4["responders"] >= 1 and s5 and s5["responders"] >= 1) or not bukan_veto
                    else:
                        trace["entry_diblokir_panel"] = "penantang kurang responden (%d < %d)" % (s3["responders"], MIN_RESPONDERS)
                elif cand:
                    trace["entry_diblokir_panel"] = "analis pasar kurang responden"
        except TimeoutError:
            trace["entry_diblokir_panel"] = "batas waktu panel"
            log.warning("[ORCH_V2] panel melewati batas waktu, Ketua memutuskan dengan masukan yang sudah ada")
        sb_loc = None
        if t_loc is not None:
            try:
                sb_loc, res_loc = await asyncio.wait_for(t_loc, timeout=max(5.0, float(LOKAL_ANALIS.get("timeout", 150)) + 5 - (time.time() - t_loc0)))
                for r_ in res_loc:
                    trace["per_model"].append({"stage": "analis_pasar", "model": r_.get("model"), "ok": bool(r_.get("ok")), "ms": r_.get("latency_ms"),
                                               "error": r_.get("error", ""), "cuplikan": ""})
            except Exception:                                          # noqa: BLE001
                t_loc.cancel()
                trace["per_model"].append({"stage": "analis_pasar", "model": LOKAL_ANALIS["name"], "ok": False, "ms": None, "error": "bayangan lokal tidak selesai", "cuplikan": ""})
        trace["veto_pairs"] = veto
        trace["jury"] = (s5 or {}).get("jury", {})
        trace["analis"] = {p: round(_rata_skor(s1, p), 2) for p in cand_pairs if s1 and _rata_skor(s1, p) is not None}
        trace["harga"] = {str(s_.get("pair")): _num(s_.get("price")) for s_ in cand}
        trace["harga_posisi"] = {str(p_.get("pair")): _num(p_.get("current_price")) for p_ in positions}
        trace["skor_model"] = {
            "analis": _per_model(s1["scores"] if s1 else {}, "score"),
            "penantang": _per_model((s3 or {"votes": {}})["votes"], "cancel"),
            "risk": _per_model((s4 or {"reviews": {}})["reviews"], "risk"),
            "juri": (s5 or {}).get("per_model", {}),
        }
        trace["penantang"] = {p: [round(v["cancel"], 2) for v in vs] for p, vs in (s3 or {"votes": {}})["votes"].items()}
        if sb1 is not None:                                              # skor bayangan staf cadangan: masuk pengukuran kemampuan, tidak memengaruhi keputusan
            trace["bayangan"] = {"analis": _per_model(sb1["scores"], "score")}
            trace["skor_model"]["analis"] = dict(trace["skor_model"].get("analis") or {}, **trace["bayangan"]["analis"])
            if sb3 is not None:
                trace["bayangan"]["penantang"] = _per_model(sb3["votes"], "cancel")
                trace["skor_model"]["penantang"] = dict(trace["skor_model"].get("penantang") or {}, **trace["bayangan"]["penantang"])
        if sb_loc is not None:
            lk = _per_model(sb_loc["scores"], "score")
            trace["bayangan"] = dict(trace.get("bayangan") or {}, analis_lokal=lk)
            trace["skor_model"]["analis"] = dict(trace["skor_model"].get("analis") or {}, **lk)
        trace["biaya"] = {p: {k: v for k, v in b.items() if k in ("sl_pct", "target_pct", "target_source", "cost_R", "gross_R", "net_rr", "lolos", "alasan")} for p, b in biaya.items()}
        trace["keuangan"] = ({p: {"realistis": round(sum(d["realistis"]) / len(d["realistis"]), 2) if d["realistis"] else None, "veto": d["veto"]} for p, d in s6["fin"].items()} if s6 else {})
        trace["bendahara"] = ({"status": bendahara["status"], "teks": bendahara["teks"], "catatan": bendahara.get("catatan")} if bendahara else None)

        # Ketua (V1 prompt + panel) dipanggil oleh pemanggil sinkron; di sini kembalikan konteks panel
        panel_teks = _panel_ctx_teks(cand_pairs, s1 or {"scores": {}}, s2, s3 or {"votes": {}}, s4, s5, veto,
                                     blok_risk, posisi, panel_ok if cand else True, biaya=biaya, fin=(s6 or {}).get("fin"), bendahara=bendahara)
        trace["posisi"] = ({p: {"hint": d["hint"][:2], "invalid": d["invalid"][:1], "near_sl": d["near_sl"][:1]}
                            for p, d in posisi["per_pair"].items()} if posisi else {})
        if posisi and posisi.get("lokal_results"):
            trace["posisi_lokal"] = posisi.get("lokal") or {}
            for r_ in posisi["lokal_results"]:
                trace["per_model"].append({"stage": "panel_posisi", "model": r_.get("model"), "ok": bool(r_.get("ok")), "ms": r_.get("latency_ms"),
                                           "error": r_.get("error", ""), "via": r_.get("via") or "", "cuplikan": ""})
    return {"panel_teks": panel_teks, "veto": veto, "blok_risk": blok_risk, "jury": trace["jury"],
            "cover": set(cand_pairs), "panel_ok": panel_ok if cand else True, "trace": trace,
            "ms": int((time.time() - t0) * 1000), "cand": cand, "cand_text": cand_text, "biaya": biaya,
            "raw": {"s1": s1, "s2": s2, "s3": s3, "s4": s4, "s6": s6, "posisi": posisi, "bendahara": bendahara}}


def _harga_peta(shortlist: list[dict], positions: list[dict]) -> dict[str, float]:
    h: dict[str, float] = {}
    for s_ in shortlist:
        v = _num(s_.get("price"))
        if v:
            h[str(s_.get("pair"))] = v
    for p_ in positions:
        v = _num(p_.get("current_price"))
        if v:
            h[str(p_.get("pair"))] = v
    return h


def _tiga_fungsi(keputusan: dict, panel: dict, veto: dict, dibuang: list[dict], positions: list[dict]) -> tuple[dict, list[dict]]:
    """Ringkas keputusan siklus menjadi tiga fungsi orkestra (entry / hold / exit) + baris untuk memori."""
    trace = panel["trace"]
    harga_c, harga_p = trace.get("harga") or {}, trace.get("harga_posisi") or {}
    fungsi: dict[str, list] = {"entry": [], "hold": [], "exit": []}
    rows: list[dict] = []
    ent = {str(e.get("pair")): e for e in keputusan.get("entries", [])}
    drop = {str(d["pair"]): d["alasan"] for d in dibuang if d.get("jenis") == "entry"}
    analis, cancel, jury = trace.get("analis") or {}, trace.get("penantang") or {}, trace.get("jury") or {}
    for s_ in panel["cand"]:
        pair = str(s_.get("pair"))
        if pair in ent:
            aksi, alasan, conf = "ENTRY", str(ent[pair].get("reason", "")), _num(ent[pair].get("confidence"))
        elif pair in veto:
            aksi, conf = "VETO", None
            alasan = "; ".join(veto[pair].get("alasan") or []) or "diveto penantang"
        elif pair in drop:
            aksi, alasan, conf = "DIBUANG_AUDIT", drop[pair], None
        else:
            aksi, conf = "SKIP", None
            cv = cancel.get(pair) or []
            alasan = (f"tidak dipilih Ketua; analis {analis.get(pair, 'n/a')}, cancel maks "
                      f"{max(cv) if cv else 'n/a'}, juri {jury.get(pair, 'n/a')}")
        pnl = {"analis": analis.get(pair), "cancel": cancel.get(pair), "juri": jury.get(pair)}
        if str(s_.get("arah") or "").lower() == "short":
            pnl["arah"] = "short"                                      # pelajaran/pengalaman menilai return dalam arah keputusan
        fungsi["entry"].append({"pair": pair, "aksi": aksi, "keyakinan": conf, "alasan": alasan[:300],
                                **({"arah": "short"} if str(s_.get("arah") or "").lower() == "short" else {})})
        rows.append({"fungsi": "entry", "pair": pair, "aksi": aksi, "keyakinan": conf, "harga": harga_c.get(pair),
                     "alasan": alasan, "panel": pnl})
    _pos_short = {str(p_.get("pair")) for p_ in positions if str(p_.get("direction") or "long").lower() == "short"}
    for h_ in keputusan.get("holds", []):
        pair = str(h_.get("pair"))
        fungsi["hold"].append({"pair": pair, "aksi": "HOLD", "alasan": str(h_.get("reason", ""))[:300], **({"arah": "short"} if pair in _pos_short else {})})
        rows.append({"fungsi": "hold", "pair": pair, "aksi": "HOLD", "harga": harga_p.get(pair),
                     "alasan": str(h_.get("reason", "")), "panel": ({"arah": "short"} if pair in _pos_short else None)})
    for x_ in keputusan.get("exits", []):
        pair = str(x_.get("pair"))
        fungsi["exit"].append({"pair": pair, "aksi": "EXIT", "alasan": str(x_.get("reason", ""))[:300], **({"arah": "short"} if pair in _pos_short else {})})
        rows.append({"fungsi": "exit", "pair": pair, "aksi": "EXIT", "harga": harga_p.get(pair),
                     "alasan": str(x_.get("reason", "")), "panel": ({"arah": "short"} if pair in _pos_short else None)})
    return fungsi, rows


def _buang_stabil(shortlist: list[dict]) -> tuple[list[dict], list[str]]:
    """Lapis pertahanan kedua: buang aset terpatok $1 yang lolos daftar stablecoin (mis. XUSD). Daftar resmi: STABLECOIN_FX_BASES + pair twin;
    tambahan heuristik: harga 0.97-1.03 dengan ATR < 0.5% (tidak mungkin mencapai TP/SL layak)."""
    keep, drop = [], []
    try:
        from core.analysis.asset_classifier import is_stablecoin_twin_pair
    except Exception:                                                  # noqa: BLE001
        is_stablecoin_twin_pair = lambda p: False                       # noqa: E731
    for s in shortlist or []:
        pair = str(s.get("pair", ""))
        harga, atr = _num(s.get("price")), _num(s.get("atr_pct"))
        terpatok = harga is not None and 0.97 <= harga <= 1.03 and atr is not None and atr < 0.5
        try:
            twin = bool(is_stablecoin_twin_pair(pair))
        except Exception:                                              # noqa: BLE001
            twin = False
        (drop if (twin or terpatok) else keep).append(pair if (twin or terpatok) else s)
    return keep, drop


def evaluate_master_decision_v2(shortlist: list[dict], sentiment: dict, risk: dict, positions: list[dict],
                                equity: float = 0, *, gerbang_entry_tutup: str = "",
                                n_shortlist_ditahan: int = 0, context: dict | None = None) -> dict | None:
    """Pemutus utama V2. Mengembalikan dict yang sama bentuknya dengan evaluate_master_decision (V1) + 'v2'.

    Tiga fungsi orkestra: ENTRY (kandidat baru), HOLD (tinjau posisi), EXIT (tutup posisi). Setiap siklus dicatat
    ke memori (v2_memory) dan percakapan tim ke v2_live/v2_chat; siklus berikutnya membaca keputusan sebelumnya."""
    if not OLLAMA_API_KEY and not _lokal():
        return None                                       # tanpa kunci cloud: pakai V1 (tier lokal/VPS)
    context = context or {}
    shortlist, _dibuang_stabil = _buang_stabil(shortlist)
    if _dibuang_stabil:
        log.info("[ORCH_V2] kandidat stablecoin/terpatok dibuang: %s", ", ".join(_dibuang_stabil))
    if not shortlist and not positions:
        return {"entries": [], "exits": [], "holds": [], "analysis": "Tidak ada shortlist, tidak ada posisi"}
    run_id = str(int(time.time() * 1000))
    jalur = "hold" if context.get("_jalur") == "hold" else "entry"
    _mulai_scan_jev(shortlist, sentiment, risk, jalur, gerbang_entry_tutup)
    live.set_jalur(jalur)                                  # thread worker ini = satu jalur
    entry_diizinkan = bool(shortlist) and not gerbang_entry_tutup and jalur == "entry"
    live.mulai(run_id, {"n_shortlist": len(shortlist), "n_posisi": len(positions), "entry_diizinkan": entry_diizinkan,
                        "jalur": jalur})
    hasil = None
    try:
        hasil = _evaluasi(run_id, shortlist, sentiment, risk, positions, equity, gerbang_entry_tutup,
                          n_shortlist_ditahan, context, entry_diizinkan)
        return hasil
    finally:
        try:
            v2 = (hasil or {}).get("v2") or {}
            live.selesai(v2.get("fungsi"), {"model": (hasil or {}).get("model"), "pipeline_ms": (hasil or {}).get("pipeline_ms"),
                                            "analysis": str((hasil or {}).get("analysis", ""))[:500],
                                            "veto": list((v2.get("veto_pairs") or {}))})
        except Exception:
            log.debug("[ORCH_V2] live.selesai gagal", exc_info=True)


def _blok_biaya_ketua() -> str:
    """Bagian B patch v3.1-cost-aware: struktur biaya untuk Ketua (angka dihitung Python; Ketua hanya menimbang)."""
    if not _cpf.aktif():
        return ""
    c = _cpf.cfg()
    rt = _cpf.roundtrip_cost_pct(c)
    return (f"\n## STRUKTUR BIAYA (WAJIB DIPERTIMBANGKAN)\n"
            f"Setiap trade menanggung biaya round trip sekitar {rt:.2f}% dari nilai posisi: fee beli+jual, slippage beli+jual, dan pajak final atas NILAI JUAL "
            f"(bukan dari untung; tetap dibayar walau rugi). Harga harus bergerak searah posisi (naik untuk long, turun untuk short) sekitar {rt:.2f}% hanya untuk impas; trade kalah merugi lebih dari 1R karena biaya ikut dibayar; "
            "trade sering bertarget kecil menguras modal. Lebih sedikit trade dengan gerakan besar selalu lebih baik daripada banyak trade bergerak kecil.\n"
            "Tiap kandidat memuat baris BIAYA: sl_pct, target_pct (+ sumber resistance/atr), cost_R, gross_R, net_rr, breakeven_move_pct — SUDAH dihitung Python, jangan dihitung ulang atau diubah.\n"
            "CARA MENIMBANG: (1) nilai apakah target_pct REALISTIS tercapai dalam 1-7 hari (tren 4H, ADX, struktur, volume, sentimen, berita); net_rr tinggi dengan target tak masuk akal harus ditolak. "
            "(2) target dari 'atr' lebih diragukan daripada dari 'resistance'. (3) bila kualitas setup sama, pilih net_rr lebih tinggi. (4) bila ragu gerakannya cukup menutup biaya, JANGAN entry; "
            "sebut penolakan karena biaya di analysis dengan awalan 'COST:'. (5) masukan Direktur Keuangan/Komite Target dan status Bendahara ada di panel; veto-biaya mereka dipertimbangkan serius.\n"
            "ATURAN: tidak ada target profit harian/mingguan; jangan trade untuk mengejar angka, menutup rugi sebelumnya, atau karena 'sudah lama tidak trade'. entries: [] adalah jawaban normal dan sering terbaik. "
            "Kamu tidak menentukan SL, TP, ukuran, atau aturan risiko — itu Python.\n")


def _blok_disiplin_rugi(positions) -> str:
    """10 Okt 2026 (disetujui Pemilik): Ketua cenderung menahan rugi terlalu lama dengan alasan 'masih noise'.
    Panduan berpikir untuk posisi yang sudah rugi >=2%: HOLD harus dibuktikan dengan angka pemulihan, bukan sekadar 'tesis utuh'.
    Tidak mengubah SL/pagar risiko/ukuran; hanya meminta bukti sebelum menahan."""
    rugi = []
    for p in positions or []:
        pnl = _num(p.get("pnl_pct"), 0) or 0
        # 17 Okt 2026: ambang proporsional terhadap jarak SL (SL kini k x ATR4H, 4-8%): rugi >= max(2%, 40% jarak SL) wajib bukti; >= max(3,5%, 65%) condong EXIT.
        # Dulu angka tetap 2/3,5% membuat posisi ber-SL lebar dipaksa keluar di derau.
        try:
            _cur, _slp = _num(p.get("current_price")), _num(p.get("stop_loss"))
            _ent = _num(p.get("entry_price"))
            _jsl = abs(_slp / _ent - 1) * 100 if (_slp and _ent) else 0.0
        except Exception:                                          # noqa: BLE001
            _jsl = 0.0
        # 18 Okt 2026 (analisa exit): ambang bukti max(2,5%, 50% jarak SL), supaya posisi tidak dipotong tepat di titik balik.
        # Ambang exit tetap max(3,5%, 65%).
        p["_ambang_bukti"], p["_ambang_exit"] = max(2.5, 0.5 * _jsl), max(3.5, 0.65 * _jsl)
        if pnl <= -p["_ambang_bukti"]:
            rugi.append((str(p.get("pair", "?")), pnl, _num(p.get("hold_min"), 0) or 0, _jarak_sl(p),
                         "short" if str(p.get("direction") or "long").lower() == "short" else "long"))
    if not rugi:
        return ""
    L = ["\nDISIPLIN RUGI (posisi berikut sudah rugi melewati ambang bukti = max(2,5%, 50% jarak SL)):"]
    L += [f"- {pr} {ar.upper()}: {pnl:+.2f}% setelah {h:.0f} menit, jarak ke SL {d}" for pr, pnl, h, d, ar in rugi]
    L.append("ATURAN (sadar arah): menahan (HOLD) sah bila reason memuat BUKTI BERANGKA SEARAH POSISI — untuk LONG: harga/RSI/MACD berbalik naik atau volume >= 1.3x di candle naik; "
             "untuk SHORT: harga/RSI/MACD berbalik turun atau volume >= 1.3x di candle turun. TESIS TREN YANG MASIH UTUH JUGA BUKTI bila disebut dengan angka "
             "(mis. SHORT: ADX >= 25 dengan -DI > +DI dan harga di bawah EMA; LONG: ADX >= 25 dengan +DI > -DI dan harga di atas EMA) — pantulan melawan tren yang masih jauh "
             "dari SL adalah derau; biarkan SL yang bekerja. EXIT bila tren sudah BERBALIK melawan posisi (DI bersilang / harga menembus EMA melawan posisi) atau tanpa bukti sama sekali. "
             "'Masih noise' / 'tesis utuh' TANPA angka bukan bukti. Posisi rugi >= max(3,5%, 65% jarak SL): EXIT kecuali ada bukti kuat. Ini panduan; pagar risiko dan SL tetap berlaku.\n")
    return "\n".join(L)


def _blok_peluang(cand: list[dict], jury: dict, veto, blok, positions=None) -> str:
    """9 Okt 2026 (saran Pemilik): Ketua harus membaca data pasar & MENCARI peluang yang logis, bukan berhenti di 'pasar bearish'.
    Panduan berpikir (bukan perintah eksekusi): tidak mengubah ambang, pagar risiko, ukuran, atau persetujuan Pemilik."""
    if not cand:
        return ""
    ch = [_num(s.get("change_24h")) for s in cand]
    ch = [x for x in ch if x is not None]
    rs = [_num(s.get("rsi")) for s in cand]
    rs = [x for x in rs if x is not None]
    naik = sum(1 for x in ch if x > 0)
    med = sorted(ch)[len(ch) // 2] if ch else None
    ramai = [str(s.get("pair")) for s in cand if (_num(s.get("vol_ratio"), 0) or 0) >= 1.5]
    layak = sorted(((p, v) for p, v in (jury or {}).items() if v >= MIN_JURY_BUY and p not in veto and p not in blok), key=lambda x: -x[1])
    L = ["\nPERBURUAN PELUANG (panduan berpikir Ketua; data pasar siklus ini):",
         f"- napas pasar kandidat: {naik} dari {len(ch)} naik 24 jam, median 24j {('%+.1f%%' % med) if med is not None else '?'}; "
         f"RSI<30: {sum(1 for x in rs if x < 30)}, RSI>70: {sum(1 for x in rs if x > 70)}; volume ramai (>=1.5x): {', '.join(ramai[:5]) or 'tidak ada'}"]
    if layak:
        L.append("- lolos juri (skor >= ambang): " + ", ".join(f"{p} {v:.0f}" for p, v in layak[:6]))
    L += ["PRINSIP ARAH: RSI/kenaikan 24 jam BUKAN penentu. RSI tinggi bisa tren berlanjut ATAU puncak; RSI rendah bisa pantulan ATAU jatuh berlanjut. "
          "Pakai baris SKENARIO per pair beserta bukti dan kontra-buktinya — LONG_LANJUT = tren naik berlanjut (long), LONG_PANTUL = sudah turun lalu memantul dari DASAR (long), SHORT_LANJUT = tren turun berlanjut (short), SHORT_BALIK = sudah naik lalu berbalik dari PUNCAK (short), TIDAK_JELAS = skip; oversold/RSI rendah TIDAK pernah SHORT_BALIK; "
          "long dan short sama sahnya, pilih arah yang buktinya paling kuat dan TIDAK_JELAS berarti skip. Sebut skenario dan buktinya di analysis.",
          "ARAH PER PAIR (Pemilik): long/short diputuskan dari bukti MASING-MASING pair, bukan dari kondisi pasar keseluruhan. KECENDERUNGAN PASAR "
          "hanya konteks; 'pasar sedang turun/naik' saja bukan alasan memilih atau menolak sebuah pair.",
          "MISI BELAJAR (arahan Pemilik 17 Okt 2026): tugas utama tim adalah MENEMUKAN pair yang menang (long atau short) dan bot hanya belajar dari posisi "
          "yang dibuka. Target minimal 2 entry per hari. Bila ada kandidat yang lolos semua pagar dan tidak punya kontra-bukti berangka, PILIH 1-2 terbaik "
          "dan masuk — ukuran kecil (size_pct 0.03-0.06) bila keyakinan sedang, normal bila tinggi. 'Belum ada konfirmasi sempurna' atau 'lebih aman menunggu' "
          "BUKAN alasan skip. Untung dikunci Python secara bertahap mendekati puncak (tangga keluar 30%/30% + trailing sisa), rugi dibatasi SL — "
          "jadi risiko tiap entry sudah terukur.",
          "LARANGAN ALASAN LEMAH (disetujui Pemilik): (a) 'RSI tinggi/ekstrem' atau 'RSI rendah' BUKAN alasan menolak bila SKENARIO searah didukung ADX/volume/struktur — "
          "sebut kontra-bukti dari baris SKENARIO bila ingin menolak; (b) kandidat bertanda EKSPLORASI SAH walau net_rr di bawah ambang utama (Pemilik mengizinkan ukuran kecil "
          "untuk belajar) — jangan menolaknya karena 'net_rr di bawah ambang', nilai kualitas setupnya saja; (c) nilai ULANG tiap siklus dari data siklus ini: "
          "'sudah di-SKIP sebelumnya' atau 'tidak ada alasan baru' bukan alasan. " + (
              "Veto penantang, risk reviewer, keuangan, gerbang biaya, dan aturan yang dipelajari adalah INFORMASI untukmu: hanya kandidat yang kamu setujui yang dibuka, dan kamu yang bertanggung jawab atas putusan itu."
              if _ketua_penuh() else
              "Kandidat yang lolos semua pagar dengan skor juri tinggi dan skenario searah akan dieksekusi sebagai MUFAKAT TIM walau kamu tidak memilihnya — bila kamu tidak setuju, tulis kontra-bukti berangka di analysis."),
          "INSTRUKSI: (1) Untuk SETIAP pair yang lolos juri, beri satu penilaian berbasis ANGKA (RSI/EMA/MACD/ADX/volume/ATR/kekuatan relatif), bukan sekadar "
          "'pasar bearish'. (2) Tren turun pasar adalah risiko, BUKAN alasan menolak otomatis: cari pair yang kuat relatif terhadap pasar (naik saat yang lain turun, volume masuk, "
          "reversal terkonfirmasi: RSI keluar dari jenuh jual + MACD berbalik + volume di atas rata-rata) dan beri porsi lebih kecil bila keyakinan sedang. "
          "(3) Bila tetap tidak masuk, tulis di analysis 1-3 PEMANTAUAN: pair + syarat pemicu angka yang akan membuatnya layak (mis. 'PYTH bila RSI>45 & vol>1.3x'), "
          "agar tim bisa belajar dari hasilnya; tulis juga di JSON field \"pemantauan\":[{\"pair\":\"PYTH/USDT\",\"pemicu\":\"RSI>45 dan vol_ratio>=1.3\"}] "
          "(pemicu memakai RSI, vol_ratio, atau harga dengan > atau <; sistem akan mengecek otomatis dan melaporkan hasilnya padamu). (4) Tetap logis: tanpa bukti data jangan dipaksa; jangan mengarang angka atau pair di luar daftar. "
          "Ini panduan, tidak mengubah pagar risiko atau persetujuan Pemilik.\n"]
    if not positions:
        L.append("CATATAN: saat ini TIDAK ada posisi terbuka, jadi JANGAN menulis tentang 'potong rugi', 'exit', atau 'posisi tidak bergerak'. "
                 "Analysis (maks 4 kalimat) wajib menyebut minimal 3 pair teratas juri dengan angka RSI/ADX/volume/skor juri dan alasan masuk atau tidaknya.\n")
    return "\n".join(L)


def _evaluasi(run_id, shortlist, sentiment, risk, positions, equity, gerbang_entry_tutup, n_shortlist_ditahan,
              context, entry_diizinkan) -> dict | None:
    from core.brain import orchestrator as o1
    t0 = time.time()
    try:                                                               # setelan karyawan Python (Ketua/Pemilik) -> berlaku siklus ini
        from core.brain import v2_python as _vpy0
        _vpy0.terapkan_tersimpan()
        live.event("python", "python", "working")
        from core.brain import bukti_historis as _bh0
        _bh0.segarkan_jika_perlu()                                     # status GC4 per pair (thread latar, tiap 60 menit)                      # karyawan Python mulai menyaring (tampil di kantor)
    except Exception:                                                  # noqa: BLE001
        pass
    harga_peta = _harga_peta(shortlist, positions)
    riwayat_posisi = mem.konteks_prompt([], harga_peta, positions) if positions else ""

    jalur = live._jalur_var.get()
    # Jalur entry tidak menggandakan panel posisi bila jalur hold hidup (hold = satu-satunya pemutus posisi).
    hold_sehat = jalur == "entry" and bool(positions) and o1._hold_sehat()
    # slot penuh / gerbang risiko tutup: unit yang menganggur (analis pasar) ikut memberi pendapat atas posisi terbuka
    bantu = bool(positions) and bool(context.get("_slots_full") or not risk.get("allowed", True)) and not hold_sehat
    bantu = bantu or (jalur == "hold" and bool(positions) and bool(context.get("_slots_full") or not risk.get("allowed", True)))
    try:
        from core.brain import v2_tier as _vt
        tier_pra = _vt.klasifikasi_python(positions) if (positions and _vt.aktif()) else {}
        pos_panel = [p_ for p_ in positions if not (_vt.mode("hold") == "enforce" and (tier_pra.get(str(p_.get("pair"))) or {}).get("tier") == "python_sehat")]
        panel = asyncio.run(_jalankan(context, shortlist, sentiment, risk, [] if hold_sehat else pos_panel, equity,
                                      entry_diizinkan, riwayat_posisi, bantu, posisi_semua=positions))
    except Exception:
        log.error("[ORCH_V2] panel gagal total — memakai Master V1", exc_info=True)
        return None
    trace = panel["trace"]
    try:
        if _vt.aktif() and positions and not hold_sehat:
            _vt.catat_tinjauan([p_ for p_ in pos_panel])           # posisi yang baru ditinjau LLM: kondisi ini jadi pembanding pemburukan tesis
    except Exception:                                                  # noqa: BLE001
        pass

    # ── Stage 6: Ketua = Master V1 (aturan lengkap) + ringkasan panel + RIWAYAT keputusan sebelumnya ──
    veto, blok = panel["veto"], panel["blok_risk"]
    sl_untuk_ketua = list(panel["cand"]) if _ketua_penuh() else [s for s in panel["cand"] if str(s.get("pair")) not in veto and str(s.get("pair")) not in blok]
    if not panel["panel_ok"] and not _ketua_penuh():
        sl_untuk_ketua = []                                # panel entry tidak lengkap -> fail-closed; saat Ketua penuh panel hanya masukan
    riwayat_ketua = mem.konteks_prompt([str(s.get("pair")) for s in sl_untuk_ketua], harga_peta, positions)
    _py_blok = ""
    try:
        from core.brain import v2_experience as _vx
        riwayat_ketua += _fil.blok_ketua()                 # filosofi trading tim (gaya Michael Marcus), panduan berpikir
        riwayat_ketua += _vx.prompt_block()                # pengalaman terukur dari keputusan tim sendiri
        from core.brain import v2_rekan as _rk
        riwayat_ketua += _rk.blok_prompt([str(s_.get("pair")) for s_ in sl_untuk_ketua], positions)
        from core.brain import gaya_adaptif as _gam
        riwayat_ketua += _gam.blok_prompt()                # hasil per gaya trading (nyata + bayangan)
        from core.brain import aturan_belajar as _abk
        riwayat_ketua += _abk.blok_prompt()                # aturan yang telah dipelajari tim   # pertimbangan tambahan dari mesin rekan (fakta saja, data sendiri diutamakan)
        try:
            from core.brain import bukti_setup as _bsk
            riwayat_ketua += _bsk.blok_ketua()                 # bukti setup sendiri + efisiensi exit (memori sebagai sumber keputusan)
        except Exception:                                      # noqa: BLE001
            pass
        try:
            from core.brain import bukti_historis as _bhk
            riwayat_ketua += _bhk.blok_ketua()                 # uji balik historis sinyal GC4 (pembanding)
        except Exception:                                      # noqa: BLE001
            pass
        try:
            from core.brain import v2_python as _vpy2
            _py_blok = _vpy2.blok_ketua()                      # karyawan Python di bawah Ketua: setelan yang boleh disetel Ketua
            riwayat_ketua += _py_blok
        except Exception:                                      # noqa: BLE001
            pass
        riwayat_ketua += _blok_peluang(panel["cand"], panel["jury"], veto, blok, positions)   # cari peluang dari data pasar (saran Pemilik)
        riwayat_ketua += _blok_biaya_ketua()                           # v3.1 Bagian B: struktur biaya & cara menimbang
        riwayat_ketua += _blok_disiplin_rugi(positions)                 # bukti pemulihan berangka bila menahan posisi rugi >= 2%
        from core.brain import v2_pantau as _vpn
        _vpn.perbarui(panel["cand"])
        riwayat_ketua += _vpn.blok_prompt(panel["cand"])               # pemantauan Ketua sebelumnya + hasilnya (belajar)
        from core.brain import v2_auditor as _va
        riwayat_ketua += _va.blok_prompt()                 # catatan auditor siklus lalu (masukan, tidak mengikat)
        from core.brain import v2_office as _vo
        riwayat_ketua += _vo.blok_prompt_ketua_lengkap()           # memori pribadi Ketua (kinerja unit, akurasi, hasil rapat)
        from core.brain import portfolio_sizer as _psz
        kap = context.get("kapasitas") or {}
        if kap and sl_untuk_ketua:
            # kapasitas dari konteks bot (ekuitas, terpakai, slot): Ketua menentukan size_pct per entry
            pol = _psz.kebijakan()
            if kap.get("penuh"):
                riwayat_ketua += f"\nKAPASITAS MODAL: {kap.get('alasan_penuh', 'penuh')} — TIDAK ADA ENTRY BARU siklus ini.\n"
            else:
                riwayat_ketua += (
                    "\nKAPASITAS MODAL (kamu menentukan porsi tiap entry lewat size_pct, pecahan ekuitas, mis. 0.12 = 12%):\n"
                    f"- ekuitas ${kap.get('equity', 0):,.0f}; modal terpakai {kap.get('used_pct', 0) * 100:.0f}% di {kap.get('n_open', 0)} posisi; "
                    f"sisa kapasitas {kap.get('sisa_pct', 0) * 100:.0f}% (batas total {pol['cap'] * 100:.0f}%); slot kosong {kap.get('slot_sisa', 0)} dari {pol['max_pos']}\n"
                    f"- bila dibagi rata ke sisa slot: {kap.get('rata_per_slot', 0) * 100:.1f}% per posisi. Kamu BOLEH memberi porsi lebih besar untuk peluang yang "
                    "sangat kuat (jangan menghabiskan kapasitas bila masih ada pair bagus berikutnya) dan lebih kecil bila kurang yakin.\n"
                    f"- pagar Python: {pol['min'] * 100:.0f}–{pol['max'] * 100:.0f}% per posisi; rugi maksimum per trade {pol['risk'] * 100:.1f}% ekuitas "
                    "(makin jauh stop, makin kecil porsi yang diizinkan); kelebihan dipotong otomatis. Sertakan size_pct dan alasan porsinya di setiap entry.\n")
    except Exception:
        log.debug("[ORCH_V2] blok pengalaman gagal", exc_info=True)
    # ── keputusan berjenjang (v2_tier): tim/Python memutuskan kasus rutin; Ketua hanya kasus penting ──
    tp, ent, oleh, lewati_ketua = {}, {}, "Ketua", False
    try:
        if _vt.aktif():
            pos_tier = [] if hold_sehat else positions                 # jalur entry yang posisinya diurus jalur hold: tidak ikut dinilai
            tp = _vt.klasifikasi_posisi(pos_tier, tier_pra, trace.get("posisi") or {}) if pos_tier else {}
            ent = _vt.klasifikasi_entry(panel, sl_untuk_ketua) if panel["cand"] else {}
            butuh, cand_ke = _vt.perlu_ketua(pos_tier, tp, sl_untuk_ketua, ent, len(panel["cand"]))
            lewati_ketua = (not butuh) and bool(tp or panel["cand"]) and (
                (bool(tp) and any(_vt.mode(f) == "enforce" for f in ("hold", "exit"))) or (bool(panel["cand"]) and _vt.mode("entry") == "enforce"))
            if _vt.mode("entry") == "enforce":
                sl_untuk_ketua = cand_ke
            log.info("[TIER] posisi=%s entry=%s -> %s", {k: v["tier"] for k, v in tp.items()}, {k: v["tier"] for k, v in ent.items()},
                     "TANPA Ketua" if lewati_ketua else "Ketua dipanggil")
    except Exception:                                                  # noqa: BLE001
        log.warning("[TIER] klasifikasi gagal (alur normal)", exc_info=True)
        tp, ent, lewati_ketua = {}, {}, False
    notulen = None
    if not lewati_ketua and (tp or ent):
        try:                                                           # rapat keputusan: diskusi dua arah antar LLM untuk kasus tingkat Ketua
            from core.brain import v2_rapat as _vr
            fakta_e = {str(s_.get("pair")): _baris_kandidat(s_, risk) + (" | " + _cg.baris_llm(panel["biaya"].get(str(s_.get("pair")))) if panel.get("biaya") else "")
                       for s_ in panel["cand"]}
            notulen = _vr.jalankan(run_id, panel.get("raw") or {}, tp, ent, positions, fakta_e, cepat=(jalur == "hold"))
            if notulen:
                panel = dict(panel, panel_teks=panel["panel_teks"] + notulen["teks"])
                trace["rapat"] = {"rapat_id": notulen["rapat_id"], "ms": notulen["ms"],
                                  "kasus": [{"pair": k["pair"], "jenis": k["jenis"], "tally": k["tally"], "bulat": k["bulat"], "berubah": k["berubah"]} for k in notulen["kasus"]]}
                log.info("[RAPAT] %d kasus, %dms: %s", len(notulen["kasus"]), notulen["ms"], trace["rapat"]["kasus"])
        except Exception:                                              # noqa: BLE001
            log.warning("[RAPAT] gagal (Ketua memutuskan tanpa notulen)", exc_info=True)
    if not lewati_ketua and not positions and not panel["cand"] and entry_diizinkan and shortlist and _cpf.aktif() and _cpf.mode_gerbang() == "enforce":
        lewati_ketua = True                                            # semua kandidat gugur di gerbang biaya (Python): tidak ada yang perlu diputuskan Ketua
        log.info("[TIER] %d kandidat gugur di gerbang biaya -> siklus selesai tanpa LLM", len(shortlist))
    try:                                                               # laporan karyawan Python ke kantor (siapa memutuskan siklus ini)
        _n_sehat = sum(1 for v_ in (tp or tier_pra or {}).values() if (v_ or {}).get("tier") == "python_sehat")   # klasifikasi akhir (tp)
        _bag = []
        if shortlist:
            _bag.append(f"{len(panel['cand'])} dari {len(shortlist)} kandidat lolos saringan biaya & data")
        if positions:
            _bag.append(f"{_n_sehat} dari {len(positions)} posisi sehat saya jaga sendiri")
        live.event("python", "python", "ok", teks=("; ".join(_bag) + ". " if _bag else "")
                   + ("Kasus rutin: diputuskan tim/Python, Ketua tidak dipanggil." if lewati_ketua else "Ada kasus penting: saya naikkan ke Ketua."))
    except Exception:                                                  # noqa: BLE001
        pass
    if not lewati_ketua and sl_untuk_ketua:
        try:                                                           # Analis Berita (Gemini gratis): baca berita RSS yang dikumpulkan bot untuk kandidat Ketua
            from core.brain import analis_berita as _ab
            _ab_pairs = [str(s_.get("pair")) for s_ in sl_untuk_ketua][:6]
            _bb = _ab.blok_ketua(_ab_pairs, {str(s_.get("pair")): ("short" if str(s_.get("arah") or "").lower() == "short" else "long") for s_ in sl_untuk_ketua})
            if _bb:
                riwayat_ketua += _bb
                live.event("analis_konteks", "analis-berita-gemini", "ok", teks=_bb.strip()[:380])
        except Exception:                                              # noqa: BLE001
            log.debug("[BERITA] blok Ketua gagal", exc_info=True)
    live.event("ketua", KETUA["name"], "working")
    t6 = time.time()
    if lewati_ketua:
        keputusan = _vt.keputusan_tim(positions, tp, ent, _vt.mode("hold"), _vt.mode("exit"))
        oleh = "Tim"
    else:
        keputusan = o1.evaluate_master_decision(
            sl_untuk_ketua, sentiment, risk, positions, equity,
            gerbang_entry_tutup=(gerbang_entry_tutup or ("" if sl_untuk_ketua or not panel["cand"]
                                                          else "panel V2 tidak lengkap/veto")),
            n_shortlist_ditahan=n_shortlist_ditahan, panel_ctx=panel["panel_teks"] + riwayat_ketua,
            primary_model=KETUA["name"])
        if _py_blok and keputusan.get("analysis") != "LLM tidak tersedia":
            try:
                from core.brain import v2_python as _vpy4
                _vpy4.tandai_terkirim()
            except Exception:                                          # noqa: BLE001
                pass
    ms6 = int((time.time() - t6) * 1000)
    try:
        from core.brain import v2_pantau as _vpn2
        if jalur == "entry" and keputusan.get("pemantauan"):
            _vpn2.catat(keputusan.get("pemantauan"), panel["cand"])
    except Exception:                                                  # noqa: BLE001
        log.debug("[ORCH_V2] catat pemantauan gagal", exc_info=True)
    model_dipakai = str(keputusan.get("model", ""))
    try:                                                               # VALIDASI KLAIM (18 Okt 2026, ide qrak/LLM_trader): angka yang dikutip Ketua harus ada di data
        _vk = None if lewati_ketua else _validasi_klaim(keputusan, getattr(o1, "_MODEL_TERPAKAI", {}).get("prompt", ""))   # hanya keputusan Ketua
        if _vk:
            trace["validasi_klaim"] = _vk
    except Exception:                                                  # noqa: BLE001
        log.debug("[ORCH_V2] validasi klaim gagal", exc_info=True)
    try:                                                               # catat HOLD Ketua -> jeda tanya-ulang posisi kritis (v2_tier)
        if not lewati_ketua and keputusan.get("analysis") != "LLM tidak tersedia":
            _pnl_pos = {str(p_.get("pair")): p_.get("pnl_pct") for p_ in positions or []}
            _ex_k = {str((x or {}).get("pair")) for x in keputusan.get("exits") or []}
            for _h in keputusan.get("holds") or []:
                _hp = str((_h or {}).get("pair") if isinstance(_h, dict) else _h)
                if _hp in _pnl_pos and _hp not in _ex_k:
                    _vt.catat_hold_ketua(_hp, _pnl_pos[_hp])
    except Exception:                                                  # noqa: BLE001
        log.debug("[ORCH_V2] catat hold Ketua gagal", exc_info=True)
    try:                                                               # Ketua menyetel karyawan Python (dijepit & dibatasi di v2_python)
        if not lewati_ketua and keputusan.get("setel_python"):
            from core.brain import v2_python as _vpy3
            _sp = _vpy3.setel(keputusan.get("setel_python"), "Ketua " + (model_dipakai or KETUA["name"]))
            if _sp:
                trace["setel_python"] = [{k: r.get(k) for k in ("param", "lama", "baru", "status")} for r in _sp]
                _ok = [r for r in _sp if r.get("status") == "diterapkan"]
                live.event("python", "python", "pesan", teks=("Siap, Ketua: " + "; ".join(f"{r['param']} {r['lama']:g}→{r['baru']:g}" for r in _ok)) if _ok
                           else ("Maaf Ketua, setelan tidak bisa diterapkan: " + "; ".join(f"{r['param']} ({r['status']})" for r in _sp))[:400])
    except Exception:                                                  # noqa: BLE001
        log.debug("[ORCH_V2] setel python gagal", exc_info=True)
    ketua_ok = keputusan.get("analysis") != "LLM tidak tersedia"
    live.event("ketua", KETUA["name"], "ok" if ketua_ok else "gagal", ms=ms6,
               teks=str(keputusan.get("analysis", ""))[:380] or None)
    if oleh == "Tim":
        trace["stages"]["ketua"] = {"models": 0, "dikirim": 0, "latency_ms": 0}
        trace["diputuskan_oleh"] = "Tim/Python (Ketua dilewati)"
        live.event("ketua", KETUA["name"], "ok", ms=0, teks="Tidak dipanggil: kasus rutin diputuskan tim/Python")
    else:
        trace["stages"]["ketua"] = {"models": 1 if ketua_ok else 0, "dikirim": 1, "latency_ms": ms6}
        trace["per_model"].append({"stage": "ketua", "model": model_dipakai or KETUA["name"],
                                   "ok": ketua_ok, "ms": ms6, "error": ""})
        trace["diputuskan_oleh"] = "Ketua"
        if KETUA["name"] not in model_dipakai:
            trace["fallback"] = model_dipakai or "tidak ada"

    # WEWENANG KETUA LOKAL KECIL (15 Okt 2026): saat Ketua jatuh ke model lokal kecil (mis. qwen3:8b), exit-nya hanya sah untuk posisi yang
    # rugi >= HOLD_MIN_RUGI_EXIT_PCT; posisi lain tetap HOLD (model kecil pernah menutup short dengan alasan logika long).
    try:
        if "lokal" in str(model_dipakai).lower() and (keputusan.get("exits") or []):
            _amb = float(os.environ.get("HOLD_MIN_RUGI_EXIT_PCT", "2.0") or 2.0)
            _pn = {str(p_.get("pair")): (_num(p_.get("pnl_pct"), 0) or 0) for p_ in positions}
            _sisa = []
            for x in keputusan["exits"]:
                pr = str((x or {}).get("pair"))
                if pr in _pn and _pn[pr] > -_amb:
                    log.info("[ORCH_V2] exit %s oleh Ketua lokal (%s) dibatalkan: pnl %.2f%% > -%.1f%%", pr, model_dipakai, _pn[pr], _amb)
                    trace.setdefault("exit_lokal_dibatalkan", []).append(pr)
                    continue
                _sisa.append(x)
            keputusan["exits"] = _sisa
    except Exception:                                                  # noqa: BLE001
        log.debug("[ORCH_V2] pembatasan Ketua lokal gagal", exc_info=True)

    # MUFAKAT TIM (14 Okt 2026, disetujui Pemilik): Ketua menolak SEMUA kandidat berhari-hari, termasuk yang didukung penuh data & tim
    # (mis. WAL: skenario LONG_LANJUT, ADX 61, volume 2,3x, net RR 2,34, skor juri 74 -> ditolak karena 'RSI 83 ekstrem').
    # Kandidat yang lolos SEMUA pagar Python + tidak diveto penantang/risk/keuangan + skor juri tinggi + skenario searah = MUFAKAT TIM:
    # dieksekusi dengan ukuran setengah walau Ketua tidak memilih. Tetap melewati audit deterministik & auditor lokal di bawah. MUFAKAT_MODE=off mematikan.
    try:
        if os.environ.get("MUFAKAT_MODE", "on").lower() != "off" and entry_diizinkan and panel.get("panel_ok"):
            _min_m = float(os.environ.get("MUFAKAT_MIN_JURY", "68") or 68) - (_faktor_karakter() - 1.0) * 10.0   # karakter adaptif: hasil bagus -> lebih berani
            _sudah = {str(e.get("pair")) for e in (keputusan.get("entries") or []) if isinstance(e, dict)}
            # 21 Okt 2026: rapat tim menolak BULAT (tolak > masuk, tanpa beda pendapat) -> bukan mufakat (ZEN 7-0 tolak tetap dibuka 21:30)
            for _k in ((trace.get("rapat") or {}).get("kasus") or []):
                _t = _k.get("tally") or {}
                if _k.get("jenis") == "entry" and _k.get("bulat") and int(_t.get("tolak") or 0) > int(_t.get("masuk") or 0):
                    _sudah.add(str(_k.get("pair")))
            _fin = trace.get("keuangan") or {}
            _bia = panel.get("biaya") or {}
            from core.brain import skenario as _skm
            for s_ in panel["cand"]:
                pr = str(s_.get("pair"))
                arah_c = "short" if str(s_.get("arah") or "").lower() == "short" else "long"
                b_ = _bia.get(pr) or {}
                j_ = _num(panel["jury"].get(pr), 0) or 0
                _min_pr = _min_m + ({1: -5.0, -1: 7.0}.get(int(s_.get("bias_searah") or 0), 0.0)
                                    if os.environ.get("ARAH_PASAR_MODE", "info").lower() == "bias" else 0.0)   # arah per pair (Pemilik 17 Okt): pasar hanya konteks
                _fin_enf = os.environ.get("COST_FINANCE_MODE", "advisory").strip().lower() == "enforce"   # advisory: veto Keuangan hanya saran
                # 21 Okt 2026: penyesuaian bukti sudah masuk skor juri (kualitas entry relatif) — tidak ditambahkan lagi di sini
                if (pr in _sudah or pr in veto or pr in blok or (_fin_enf and (_fin.get(pr) or {}).get("veto")) or not b_.get("lolos") or b_.get("eksplorasi")
                        or j_ < _min_pr or _skm.ARAH.get(str(s_.get("skenario") or "")) != arah_c):
                    continue
                keputusan.setdefault("entries", []).append({
                    # 21 Okt 2026: lantai MIN_CONFIDENCE (sama seperti trade belajar) — juri 55-59 dulu jadi keyakinan 0.55-0.59 lalu dibuang audit (10x dalam 2 hari)
                    "pair": pr, "confidence": round(max(MIN_CONFIDENCE, min(0.95, j_ / 100.0)), 2), "size_pct": 0.06, "mufakat": True,
                    "reason": f"MUFAKAT TIM: skenario {s_.get('skenario')} searah, skor juri {j_:.0f}, net RR {b_.get('net_rr')}, tanpa veto; ukuran setengah"})
                trace.setdefault("mufakat", []).append(pr)
                log.info("[ORCH_V2] MUFAKAT TIM: %s %s juri=%.0f net_rr=%s (Ketua tidak memilih)", pr, arah_c.upper(), j_, b_.get("net_rr"))
    except Exception:                                                  # noqa: BLE001
        log.warning("[ORCH_V2] mufakat tim gagal", exc_info=True)

    # TRADE BELAJAR (17 Okt 2026, permintaan Pemilik: trading konsisten + data belajar): bila lama tanpa entry dan tim/Ketua tidak memilih apa pun,
    # satu posisi KECIL pada kandidat terbaik yang lolos semua pagar. Lihat core/brain/trade_belajar.py.
    try:
        from core.brain import trade_belajar as _tbl
        if jalur == "entry" and _tbl.aktif() and not (entry_diizinkan and panel.get("panel_ok") and not (keputusan.get("entries") or [])):
            log.info("[ORCH_V2] trade belajar dilewati: entry_diizinkan=%s panel_ok=%s entries_ketua=%d", entry_diizinkan, panel.get("panel_ok"),
                     len(keputusan.get("entries") or []))
        if (_tbl.aktif() and entry_diizinkan and panel.get("panel_ok") and not (keputusan.get("entries") or []) and jalur == "entry"):
            _ok_b, _why_b = _tbl.boleh(entry_terakhir=_tbl.entry_terakhir_ts(posisi=positions), n_aktif=len(positions or []))
            if _ok_b:
                _cand_b = panel["cand"]
                try:                                                   # 19 Okt 2026: slot short penuh -> jangan usulkan short (dulu tercatat entry belajar tanpa eksekusi)
                    from core.short import shortlib as _shl_b
                    if sum(1 for p_ in (positions or []) if _shl_b.is_short(p_)) >= _shl_b.maks_posisi():
                        _cand_b = [c_ for c_ in _cand_b if str(c_.get("arah") or "").lower() != "short"]
                    if sum(1 for p_ in (positions or []) if not _shl_b.is_short(p_)) >= _shl_b.maks_posisi_long():
                        _cand_b = [c_ for c_ in _cand_b if str(c_.get("arah") or "").lower() == "short"]
                except Exception:
                    pass
                _s_b = _tbl.pilih(_cand_b, panel["jury"], panel.get("biaya") or {}, veto, blok, trace.get("keuangan") or {}, set())
                if _s_b and _ketua_penuh():                         # Ketua penuh: pilihan trade belajar hanya dicatat sebagai bayangan, tanpa order
                    _catat_belajar_bayangan(_s_b, panel, run_id)
                    _s_b = None
                elif not _s_b:
                    log.info("[ORCH_V2] trade belajar: tidak ada kandidat yang lolos syarat (%d kandidat panel)", len(panel["cand"]))
                if _s_b:
                    _pr_b = str(_s_b.get("pair"))
                    _bb = (panel.get("biaya") or {}).get(_pr_b) or {}
                    _jb = _num(panel["jury"].get(_pr_b), 0) or 0
                    _sz = float(os.environ.get("BELAJAR_SIZE_PCT", "0.03") or 0.03) * _faktor_karakter()   # karakter adaptif
                    keputusan.setdefault("entries", []).append({
                        "pair": _pr_b, "confidence": round(max(MIN_CONFIDENCE, min(0.95, _jb / 100.0)), 2), "size_pct": _sz, "belajar": True,
                        "reason": f"TRADE BELAJAR: kandidat terbaik yang lolos semua pagar ({_tbl.label_skenario(_s_b)}, juri {_jb:.0f}, net RR {_bb.get('net_rr')}); ukuran kecil untuk data"})
                    trace.setdefault("_belajar_recs", []).append({"ts": time.time(), "jenis": "entry", "pair": _pr_b, "run_id": run_id, "fitur": _tbl.fitur(_s_b, _bb, _jb)})   # dicatat setelah lolos audit
                    trace["trade_belajar"] = _pr_b
                    log.info("[ORCH_V2] TRADE BELAJAR: %s juri=%.0f net_rr=%s %s", _pr_b, _jb, _bb.get("net_rr"), _tbl.label_skenario(_s_b))
            else:
                log.info("[ORCH_V2] trade belajar ditahan: %s", _why_b)
    except Exception:                                                  # noqa: BLE001
        log.warning("[ORCH_V2] trade belajar gagal", exc_info=True)

    # POLA PEMENANG (18 Okt 2026, visi Pemilik): setup yang TERBUKTI MENANG dimasuki aktif walau Ketua tidak memilih (lihat trade_belajar.pilih_pola_pemenang).
    try:
        from core.brain import trade_belajar as _tbp
        if jalur == "entry" and entry_diizinkan and panel.get("panel_ok"):
            _sudah_p = {str(e.get("pair")) for e in (keputusan.get("entries") or []) if isinstance(e, dict)} | {str(p_.get("pair")) for p_ in (positions or [])}
            _pp = _tbp.pilih_pola_pemenang(panel["cand"], panel["jury"], panel.get("biaya") or {}, veto, blok, trace.get("keuangan") or {}, _sudah_p,
                                           len(positions or []) + len(keputusan.get("entries") or []))
            if _pp:
                _s_p, _bk_p = _pp
                _pr_p = str(_s_p.get("pair"))
                _bb_p = (panel.get("biaya") or {}).get(_pr_p) or {}
                _jp = _num(panel["jury"].get(_pr_p), 0) or 0
                keputusan.setdefault("entries", []).append({
                    "pair": _pr_p, "confidence": round(max(MIN_CONFIDENCE, min(0.95, _jp / 100.0 + 0.1)), 2),
                    "size_pct": round(float(os.environ.get("POLA_SIZE_PCT", "0.05") or 0.05) * _faktor_karakter(), 4), "belajar": True, "pola_pemenang": True,
                    "reason": f"POLA PEMENANG: setup terbukti menang (skor bukti {_bk_p['skor']:+.2f}; " + "; ".join(
                        f"{k[0]} {k[2]} n={v['n']} rata {v['rata']:+.2f}%" for k, v in _bk_p['cocok']) + f"), juri {_jp:.0f}"})
                trace.setdefault("_belajar_recs", []).append({"ts": time.time(), "jenis": "entry", "pair": _pr_p, "run_id": run_id, "pola": True,
                                                              "fitur": _tbp.fitur(_s_p, _bb_p, _jp)})
                log.info("[ORCH_V2] POLA PEMENANG: %s skor bukti %+.2f juri=%.0f", _pr_p, _bk_p["skor"], _jp)
    except Exception:                                                  # noqa: BLE001
        log.warning("[ORCH_V2] pola pemenang gagal", exc_info=True)

    try:                                                               # MODE SHORT: arah entry ditetapkan Python dari setup kandidat (bukan oleh LLM)
        _arah_peta = {str(s_.get("pair")): ("short" if str(s_.get("arah") or "").lower() == "short" else "long") for s_ in shortlist}
        for _e in (keputusan.get("entries") or []):
            if isinstance(_e, dict):
                _e["direction"] = _arah_peta.get(str(_e.get("pair")), "long")
    except Exception:                                                  # noqa: BLE001
        log.debug("[ORCH_V2] penetapan arah entry gagal", exc_info=True)
    if hold_sehat:
        keputusan["exits"], keputusan["holds"] = [], []    # keputusan posisi hanya dari jalur hold

    # ── Stage 7: audit ──
    open_pairs = {str(p.get("pair")) for p in positions}
    keputusan, dibuang = audit_deterministik(
        keputusan, cover=panel["cover"], veto={} if _ketua_penuh() else veto, blok_risk={} if _ketua_penuh() else blok, jury=panel["jury"], open_pairs=open_pairs,
        n_open=len(positions), entry_diizinkan=entry_diizinkan and (panel["panel_ok"] or _ketua_penuh()))
    if keputusan.get("entries"):
        try:                                                           # peristiwa serius (hack/exploit/delisting/insolvensi) didukung judul berita -> entry dibatalkan
            from core.brain import analis_berita as _ab2
            from core.exchange import bybit_pengumuman as _bpg
            _ep = [str(e.get("pair")) for e in keputusan["entries"]]
            _blk = {**_ab2.blokir(_ep), **_bpg.blokir(_ep)}                # berita serius + pengumuman delisting RESMI Bybit
            if _blk:
                for e in [e for e in keputusan["entries"] if str(e.get("pair")) in _blk]:
                    dibuang.append({"jenis": "entry", "pair": e.get("pair"), "alasan": _blk[str(e.get("pair"))]})
                keputusan["entries"] = [e for e in keputusan["entries"] if str(e.get("pair")) not in _blk]
        except Exception:                                              # noqa: BLE001
            log.debug("[BERITA] cek blokir gagal", exc_info=True)
    if keputusan.get("entries"):
        try:
            import aiohttp

            async def _aud():
                async with aiohttp.ClientSession() as s:
                    return await _audit_lokal(s, keputusan, panel["cand_text"])
            au = asyncio.run(_aud())
            trace["stages"]["auditor"] = au["summary"]
            trace["audit_lokal"] = au["hasil"]
            for h in au["hasil"]:
                trace["per_model"].append({"stage": "auditor", "model": h["model"], "ok": h.get("pass") is not None, "via": h.get("via") or "",
                                           "ms": au["summary"]["latency_ms"], "error": h.get("error", "")})
            if au["tolak"] and _auditor_membatalkan():
                for e in keputusan["entries"]:
                    dibuang.append({"jenis": "entry", "pair": e.get("pair"), "alasan": "ditolak auditor lokal"})
                keputusan["entries"] = []
            elif au["tolak"]:                                          # 5 Nov 2026 (Pemilik): putusan Ketua yang berlaku; penolakan auditor hanya dicatat
                trace["auditor_tidak_setuju"] = [str(e.get("pair")) for e in keputusan["entries"]]
                log.info("[ORCH_V2] auditor tidak setuju, putusan Ketua tetap berlaku: %s", trace["auditor_tidak_setuju"])
        except Exception:
            log.warning("[ORCH_V2] auditor lokal gagal (entry tetap lolos audit Python)", exc_info=True)
    # PENGGANTI TRADE BELAJAR (21 Okt 2026, audit PC Lucky): trade belajar diputuskan SEBELUM audit; bila Ketua memilih entry lalu SEMUANYA dibuang
    # auditor (mis. Ketua lokal kecil memilih kandidat short tapi beralasan long), siklus berakhir tanpa entry — di PC Lucky terjadi tiap siklus.
    # Kini kandidat trade belajar (Python, skenario searah, ukuran kecil) menggantikan, melewati audit deterministik Python. BELAJAR_PENGGANTI=off mematikan.
    try:
        from core.brain import trade_belajar as _tbl3
        _dibuang_ketua = [d for d in dibuang if d.get("jenis") == "entry" and "auditor" in str(d.get("alasan") or "")]
        if (jalur == "entry" and _dibuang_ketua and not (keputusan.get("entries") or []) and not trace.get("trade_belajar")
                and os.environ.get("BELAJAR_PENGGANTI", "on").strip().lower() != "off"
                and _tbl3.aktif() and entry_diizinkan and panel.get("panel_ok")):
            _ok_g, _why_g = _tbl3.boleh(entry_terakhir=_tbl3.entry_terakhir_ts(posisi=positions), n_aktif=len(positions or []))
            if _ok_g:
                _blok_berita = {str(d.get("pair")) for d in dibuang if d not in _dibuang_ketua}
                _cand_g = [c_ for c_ in panel["cand"] if str(c_.get("pair")) not in _blok_berita]
                try:
                    from core.short import shortlib as _shl_g
                    if sum(1 for p_ in (positions or []) if _shl_g.is_short(p_)) >= _shl_g.maks_posisi():
                        _cand_g = [c_ for c_ in _cand_g if str(c_.get("arah") or "").lower() != "short"]
                    if sum(1 for p_ in (positions or []) if not _shl_g.is_short(p_)) >= _shl_g.maks_posisi_long():
                        _cand_g = [c_ for c_ in _cand_g if str(c_.get("arah") or "").lower() == "short"]
                except Exception:
                    pass
                _s_g = _tbl3.pilih(_cand_g, panel["jury"], panel.get("biaya") or {}, veto, blok, trace.get("keuangan") or {}, set())
                if _s_g:
                    _pr_g = str(_s_g.get("pair"))
                    _bg = (panel.get("biaya") or {}).get(_pr_g) or {}
                    _jg = _num(panel["jury"].get(_pr_g), 0) or 0
                    _ent_g = {"pair": _pr_g, "confidence": round(max(MIN_CONFIDENCE, min(0.95, _jg / 100.0)), 2),
                              "size_pct": float(os.environ.get("BELAJAR_SIZE_PCT", "0.03") or 0.03) * _faktor_karakter(), "belajar": True,
                              "reason": f"TRADE BELAJAR (pengganti; pilihan Ketua ditolak auditor): {_tbl3.label_skenario(_s_g)}, juri {_jg:.0f}, "
                                        f"net RR {_bg.get('net_rr')}; ukuran kecil untuk data"}
                    _kg, _dg = audit_deterministik(dict(keputusan, entries=[_ent_g]), cover=panel["cover"], veto=veto, blok_risk=blok,
                                                   jury=panel["jury"], open_pairs=open_pairs, n_open=len(positions), entry_diizinkan=True)
                    if _kg.get("entries"):
                        keputusan["entries"] = _kg["entries"]
                        trace["trade_belajar"] = _pr_g
                        trace.setdefault("_belajar_recs", []).append({"ts": time.time(), "jenis": "entry", "pair": _pr_g, "run_id": run_id,
                                                                     "fitur": _tbl3.fitur(_s_g, _bg, _jg)})
                        log.info("[ORCH_V2] TRADE BELAJAR PENGGANTI: %s juri=%.0f (%d pilihan Ketua ditolak auditor) %s", _pr_g, _jg,
                                 len(_dibuang_ketua), _tbl3.label_skenario(_s_g))
                    else:
                        dibuang.extend(_dg)
            else:
                log.info("[ORCH_V2] trade belajar pengganti ditahan: %s", _why_g)
    except Exception:                                                  # noqa: BLE001
        log.warning("[ORCH_V2] trade belajar pengganti gagal", exc_info=True)
    try:                                                               # trade belajar dicatat hanya bila lolos audit (agar kuota & pencocokan hasil benar)
        from core.brain import trade_belajar as _tbl2
        for _rec_b in trace.pop("_belajar_recs", None) or []:
            if any(str(e.get("pair")) == _rec_b["pair"] for e in (keputusan.get("entries") or [])):
                _tbl2.catat(_rec_b)
    except Exception:                                                  # noqa: BLE001
        log.debug("[ORCH_V2] catat trade belajar gagal", exc_info=True)
    trace["audit_dropped"] = dibuang
    trace["audit_pass"] = not dibuang
    ts_run = time.time()
    try:
        if notulen:
            from core.brain import v2_rapat as _vr2
            _vr2.selesaikan(notulen, keputusan, ts_run)
    except Exception:                                                  # noqa: BLE001
        log.debug("[RAPAT] selesaikan gagal", exc_info=True)
    try:
        if tp or ent:
            _vt.catat(run_id, jalur, tp, ent, keputusan, oleh)
            trace["tier"] = {"posisi": {k: v["tier"] for k, v in tp.items()}, "entry": {k: v["tier"] for k, v in ent.items()}}
    except Exception:                                                  # noqa: BLE001
        log.debug("[TIER] catat gagal", exc_info=True)
    for d in dibuang:
        log.info("[ORCH_V2] audit membuang %s %s: %s", d["jenis"], d["pair"], d["alasan"])

    # ── Tiga fungsi (entry/hold/exit) + memori keputusan ──
    fungsi, rows = _tiga_fungsi(keputusan, panel, veto, dibuang, positions)
    trace["fungsi"] = fungsi
    # ── Auditor: periksa keputusan Ketua + tinjau keputusan sebelumnya. HANYA menyampaikan (tidak mengikat). ──
    try:
        from core.brain import v2_auditor as _va
        tek = {str(s_.get("pair")): _teknikal(str(s_.get("pair"))) for s_ in panel["cand"]}
        aud_notes = _va.audit(run_id=run_id, ts=t0, jalur=jalur, keputusan=keputusan, panel=panel, positions=positions,
                              analisis_lalu=_analisis_lalu(), teknikal=tek,
                              riwayat_fn=lambda p, n: mem.riwayat(p, limit=n, sebelum=t0),
                              kritik_fn=_kritik_lokal if jalur == "entry" else None)
        trace["catatan_auditor"] = [{k: x.get(k) for k in ("jenis", "tingkat", "pair", "catatan", "sumber")} for x in aud_notes]
        for x in aud_notes[:5]:
            live.event("auditor", AUDITOR["name"], "pesan", teks=f"[{x.get('tingkat', 'info').upper()}] {x['catatan']}")
        llm_n = next((x for x in aud_notes if x.get("sumber") == "llm"), None)
        if llm_n:
            trace["per_model"].append({"stage": "auditor", "model": AUDITOR["name"], "ok": True, "ms": llm_n.get("ms"), "error": ""})
        elif aud_notes and jalur == "entry":
            trace["per_model"].append({"stage": "auditor", "model": AUDITOR["name"], "ok": False, "ms": None, "error": "ringkasan gagal"})
    except Exception:
        log.debug("[ORCH_V2] auditor gagal", exc_info=True)
    n_mem = mem.catat(run_id, t0, rows)
    try:                                                               # MODE SHORT: arah entry dikunci lagi setelah audit (audit bisa membangun ulang daftar entri)
        for _e in (keputusan.get("entries") or []):
            if isinstance(_e, dict):
                _e["direction"] = _arah_peta.get(str(_e.get("pair")), "long")
    except Exception:                                                  # noqa: BLE001
        pass

    keputusan["v2"] = trace
    keputusan["model"] = "Orchestrator V2 — Ketua " + (model_dipakai or "?")
    keputusan["pipeline_ms"] = int((time.time() - t0) * 1000)
    try:
        from core.brain import llm_team_stats as _lts
        _lts.append_run({
            "ts": ts_run, "run_id": run_id, "jalur": jalur, "pipeline_ms": int((time.time() - t0) * 1000),
            "n_cand": len(panel["cand"]),
            "stages": trace.get("stages"), "per_model": trace.get("per_model"),
            "skor_model": trace.get("skor_model"), "harga": trace.get("harga"),
            "harga_posisi": trace.get("harga_posisi"), "veto": list(veto), "jury": trace.get("jury"),
            "kualitas_entry": trace.get("kualitas_entry"),
            "audit_dropped": dibuang, "fallback": trace.get("fallback"),
            "entry_diblokir_panel": trace.get("entry_diblokir_panel"),
            "biaya": trace.get("biaya"), "keuangan": trace.get("keuangan"), "bendahara": trace.get("bendahara"), "struktur": STRUKTUR,
            "arah_short": [str(s_.get("pair")) for s_ in panel["cand"] if str(s_.get("arah") or "").lower() == "short"],
            "auditor_tidak_setuju": trace.get("auditor_tidak_setuju"), "tier": trace.get("tier"), "oleh": trace.get("diputuskan_oleh"), "posisi_lokal": trace.get("posisi_lokal"), "posisi_hint": trace.get("posisi"),
            "ketua": {
                "model": model_dipakai,
                "entries": [{"pair": e.get("pair"), "confidence": e.get("confidence"), **({"oleh": e["ketua_oleh"]} if e.get("ketua_oleh") else {})} for e in keputusan.get("entries", [])],
                "exits": [x.get("pair") for x in keputusan.get("exits", [])],
                "holds": [h.get("pair") for h in keputusan.get("holds", [])],
                "analysis": str(keputusan.get("analysis", ""))[:400],
            },
        })
    except Exception:
        log.debug("[ORCH_V2] catat statistik gagal", exc_info=True)
    n_ok = sum(1 for m in trace["per_model"] if m["ok"])
    log.info("[ORCH_V2] selesai %dms: %d/%d model OK, veto=%s, entries=%d exits=%d holds=%d, dibuang=%d, memori +%d",
             int((time.time() - t0) * 1000), n_ok, len(trace["per_model"]), list(veto), len(keputusan.get("entries", [])),
             len(keputusan.get("exits", [])), len(keputusan.get("holds", [])), len(dibuang), n_mem)
    return keputusan


# Struktur tim yang diatur Ketua (v2_struktur): pulihkan roster tersimpan saat modul dimuat
try:
    import sys as _sys
    from core.brain import v2_struktur as _vst
    if STRUKTUR == "v31" and _vst.aktif() and os.path.exists(_vst.ROSTER):
        _vst.terapkan(_sys.modules[__name__])
except Exception:                                                  # noqa: BLE001
    pass
