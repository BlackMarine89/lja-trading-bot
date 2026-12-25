"""
Orchestrator — panggilan LLM tidak boleh menyandera loop trading.

═══════════════════════════════════════════════════════════════════════
KEJADIAN 30 Sep 2026
═══════════════════════════════════════════════════════════════════════
    cycle 205 dalam 38,1 menit  ->  11,16 detik/siklus
    config LOOP_INTERVAL_SEC    ->  1 detik
    dua hari sebelumnya         ->  ~2 detik/siklus

Loop melambat 5x. Dua sebabnya:

  1. is_available() melakukan panggilan LLM cloud SUNGGUHAN tiap kali
     dipanggil (prompt "test", timeout 5s, tanpa cache) — dan main.py
     memanggilnya DUA KALI per siklus.

  2. evaluate_master_decision() tidak di-cache, padahal sentiment dan
     memory sudah. Syaratnya `shortlist or positions` praktis selalu
     benar selama ada posisi terbuka.

Biayanya bukan cuma tagihan API. Pemeriksaan exit realtime ikut melambat
5x: posisi yang dulu diperiksa tiap 2 detik jadi tiap 11 detik. Di
penurunan cepat, selisih itu dibayar dengan slippage di bawah stop —
dan setelah H48, hard stop adalah satu-satunya pengaman yang tersisa.
"""
from __future__ import annotations

import time

import pytest

from core.brain import orchestrator as O


@pytest.fixture(autouse=True)
def bersih(monkeypatch):
    O._cache.clear()
    O._cache_ts.clear()
    O._avail_cache["ts"] = 0.0
    O._avail_cache["nilai"] = None
    yield


# ── is_available: harus di-cache ─────────────────────────────────────
def test_is_available_tidak_memanggil_llm_tiap_kali(monkeypatch):
    n = {"calls": 0}

    def _palsu(*a, **k):
        n["calls"] += 1
        return "ok"

    monkeypatch.setattr(O, "_call_llm", _palsu)
    for _ in range(50):
        O.is_available()
    assert n["calls"] == 1, (
        f"{n['calls']} panggilan LLM untuk 50 pemeriksaan ketersediaan. "
        f"main.py memanggil ini 2x per siklus — tanpa cache, loop trading "
        f"menunggu jaringan tiap putaran."
    )


def test_cache_ketersediaan_kedaluwarsa(monkeypatch):
    n = {"calls": 0}
    monkeypatch.setattr(O, "_call_llm",
                        lambda *a, **k: (n.__setitem__("calls", n["calls"] + 1), "ok")[1])
    monkeypatch.setattr(O, "AVAIL_TTL_S", 1)
    O.is_available()
    O._avail_cache["ts"] = time.time() - 5     # paksa kedaluwarsa
    O.is_available()
    assert n["calls"] == 2, "cache tidak pernah kedaluwarsa — LLM mati tak terdeteksi"


def test_ketersediaan_negatif_juga_di_cache(monkeypatch):
    """LLM mati tidak boleh berarti 2 percobaan jaringan tiap siklus."""
    n = {"calls": 0}

    def _gagal(*a, **k):
        n["calls"] += 1
        return None

    monkeypatch.setattr(O, "_call_llm", _gagal)
    monkeypatch.setattr(O, "_call_local_openai", lambda *a, **k: None)
    for _ in range(20):
        assert O.is_available() is False
    assert n["calls"] == 1, (
        f"{n['calls']} percobaan saat LLM mati. Justru saat mati, "
        f"tiap percobaan membayar timeout penuh — paling mahal."
    )


# ── master decision: harus di-cache ──────────────────────────────────
def _konteks(pairs=("BTC/USDT",), posisi=()):
    return {
        "market_data": [{"pair": p, "price": 100.0, "rsi": 30.0,
                         "vol_ratio": 1.0, "atr_pct": 2.0} for p in pairs],
        "open_pairs": set(),
        "positions": [{"pair": p, "pnl_pct": 0.0} for p in posisi],
        "news_items": [], "fng": {"value": 50, "label": "Neutral"},
        "memory_scores": {}, "risk_state": {}, "equity": 10000.0,
        "regime": "SIDE",
    }


def test_master_di_cache_pada_keadaan_sama(monkeypatch):
    n = {"calls": 0}

    def _master(*a, **k):
        n["calls"] += 1
        return {"entries": [], "exits": [], "holds": [], "analysis": ""}

    monkeypatch.setattr(O, "evaluate_master_decision", _master)
    monkeypatch.setattr(O, "get_sentiment_subagent",
                        lambda *a, **k: {"score": 0, "label": "N", "summary": ""})
    monkeypatch.setattr(O, "get_memory_subagent",
                        lambda *a, **k: {"allowed": True, "reason": "OK",
                                         "pair_scores": {}})
    monkeypatch.setattr(O, "filter_shortlist_pairs", lambda *a, **k: [])

    ctx = _konteks(posisi=("BTC/USDT",))
    for _ in range(10):
        O.run_orchestrator(ctx)
    assert n["calls"] == 1, (
        f"{n['calls']} panggilan master untuk 10 siklus pada keadaan yang "
        f"SAMA. Master adalah panggilan termahal (~2-3 detik, model cloud "
        f"terbesar) dan ia menyandera loop trading."
    )


def test_master_dipanggil_ulang_saat_harga_bergerak(monkeypatch):
    """
    INTI untuk bot yang harus mandiri saat pemiliknya tidur.

    Kunci cache versi pertama hanya memuat komposisi pair. Di pasar yang
    bergerak keras, daftar pair bisa sama berjam-jam sementara harganya
    berubah drastis — dan LLM tidak pernah dipanggil ulang. Untuk pasar
    kripto yang jam ramainya jatuh saat pemilik tidur, itu cacat.
    """
    n = {"calls": 0}
    monkeypatch.setattr(O, "evaluate_master_decision",
                        lambda *a, **k: (n.__setitem__("calls", n["calls"] + 1),
                                         {"entries": [], "exits": [], "holds": [],
                                          "analysis": ""})[1])
    monkeypatch.setattr(O, "get_sentiment_subagent",
                        lambda *a, **k: {"score": 0, "label": "N", "summary": ""})
    monkeypatch.setattr(O, "get_memory_subagent",
                        lambda *a, **k: {"allowed": True, "reason": "OK",
                                         "pair_scores": {}})
    monkeypatch.setattr(O, "filter_shortlist_pairs", lambda *a, **k: [])

    def _ctx(pnl):
        c = _konteks(posisi=("BTC/USDT",))
        c["positions"] = [{"pair": "BTC/USDT", "pnl_pct": pnl}]
        return c

    O.run_orchestrator(_ctx(0.0))
    O.run_orchestrator(_ctx(0.1))      # derau — tidak boleh memicu
    assert n["calls"] == 1, "gerakan 0,1% memicu panggilan ulang — terlalu peka"

    O.run_orchestrator(_ctx(-3.0))     # gerakan berarti — WAJIB memicu
    assert n["calls"] == 2, (
        "Posisi bergerak -3% tapi LLM tidak dipanggil ulang. Bot tidak "
        "akan bereaksi pada pergerakan pasar saat pemiliknya tidur."
    )


def test_master_dipanggil_ulang_saat_posisi_berubah(monkeypatch):
    """Cache tidak boleh membuat keputusan basi terhadap perubahan nyata."""
    n = {"calls": 0}
    monkeypatch.setattr(O, "evaluate_master_decision",
                        lambda *a, **k: (n.__setitem__("calls", n["calls"] + 1),
                                         {"entries": [], "exits": [], "holds": [],
                                          "analysis": ""})[1])
    monkeypatch.setattr(O, "get_sentiment_subagent",
                        lambda *a, **k: {"score": 0, "label": "N", "summary": ""})
    monkeypatch.setattr(O, "get_memory_subagent",
                        lambda *a, **k: {"allowed": True, "reason": "OK",
                                         "pair_scores": {}})
    monkeypatch.setattr(O, "filter_shortlist_pairs", lambda *a, **k: [])

    O.run_orchestrator(_konteks(posisi=("BTC/USDT",)))
    O.run_orchestrator(_konteks(posisi=("BTC/USDT", "ETH/USDT")))
    assert n["calls"] == 2, (
        "Posisi berubah tapi master tidak dipanggil ulang — keputusan basi "
        "terhadap keadaan yang sudah berbeda."
    )
