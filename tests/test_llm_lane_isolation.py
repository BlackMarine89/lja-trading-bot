"""
Uji isolasi jalur LLM — 2026-09-17.

Jalur LLM boleh memutuskan apa pun di bukunya sendiri, tapi TIDAK BOLEH
menyentuh jalur utama. Uji ini yang menegakkannya, bukan niat baik.

Jalankan setiap kali `_ask_llm` atau isi llm_lane.py diubah — termasuk
kalau perubahannya datang dari luar (Hermes).
"""

from __future__ import annotations

import ast
import os

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LANE = os.path.join(REPO, "core", "experiments", "llm_lane.py")

FORBIDDEN_PREFIXES = ("execution", "main", "core.risk", "core.execution",
                      "core.portfolio", "capital_tracker")


def _imports() -> set[str]:
    tree = ast.parse(open(LANE, encoding="utf-8").read())
    mods: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods.add(node.module)
    return mods


def test_tidak_mengimpor_jalur_utama():
    """Isolasi struktural: jalur LLM tak boleh menyentuh engine/risk/posisi."""
    bad = [m for m in _imports()
           if any(m == p or m.startswith(p + ".") for p in FORBIDDEN_PREFIXES)]
    assert not bad, f"jalur LLM mengimpor modul jalur utama: {bad}"


def test_mati_secara_default():
    """Default HARUS mati. Menyalakan adalah keputusan sadar lewat .env."""
    from core.experiments import llm_lane

    assert llm_lane.enabled() is False
    assert llm_lane.consider_entry("BTC/USDT", 50_000.0, context={"x": 1}) is False


def test_penyaring_kebocoran_membuang_fitur_turunan_hasil():
    """
    Fitur yang diturunkan dari harga SETELAH entry tidak boleh sampai ke LLM.

    Tanpa ini LLM akan tampak jenius dan angkanya palsu — proyek ini sudah
    tiga kali tertipu pola yang sama (mfe_frac, beta regime, driver:low_trap).
    """
    from core.experiments import llm_lane

    kotor = {
        "final_edge": 0.6,
        "predictive_confidence": 0.7,
        "mfe_frac": 0.9,
        "mfe": 0.02,
        "would_have_rallied": True,
        "missed_score": 3.0,
        "high_px": 52_000,
        "low_px": 49_000,
        "pnl_pct": 3.1,
        "exit_reason": "TAKE_PROFIT",
        "outcome": "win",
    }
    bersih = llm_lane._scrub(kotor)
    assert set(bersih) == {"final_edge", "predictive_confidence"}


def test_placeholder_mengembalikan_none():
    """
    Sebelum Hermes mengisi _ask_llm, jalur ini tidak boleh membuka posisi.

    Ini yang membuat jalur aman dinyalakan lebih dulu untuk memverifikasi
    isolasi tanpa biaya LLM sama sekali.
    """
    from core.experiments import llm_lane

    assert llm_lane._ask_llm({"final_edge": 0.9}) is None


def test_siklus_penuh_dengan_llm_palsu(tmp_path, monkeypatch):
    """Masuk -> target/stop -> tutup, dengan fee. Buku sendiri, tidak bocor."""
    import config
    from core.experiments import llm_lane

    monkeypatch.setattr(config, "LLM_LANE_ENABLED", True, raising=False)
    monkeypatch.setattr(llm_lane, "_STATE", llm_lane._blank())
    monkeypatch.setattr(llm_lane, "_STATE_PATH", str(tmp_path / "s.json"))
    monkeypatch.setattr(llm_lane, "_TRADES_PATH", str(tmp_path / "t.jsonl"))
    monkeypatch.setattr(llm_lane, "_DECISIONS_PATH", str(tmp_path / "d.jsonl"))
    monkeypatch.setattr(llm_lane, "_ask_llm", lambda f: {
        "action": "enter", "confidence": 0.7,
        "stop_pct": 0.03, "target_pct": 0.06, "reason": "uji",
    })

    assert llm_lane.consider_entry("BTC/USDT", 50_000.0, context={"final_edge": 0.6})
    llm_lane.manage(lambda p: 53_100.0)          # tembus target

    snap = llm_lane.snapshot()
    assert snap["closed_count"] == 1
    assert snap["open_positions"] == 0
    assert snap["equity"] > snap["capital_initial"]      # target kena, net positif


def test_batas_panggilan_harian_mengikat(tmp_path, monkeypatch):
    """Pagar biaya harus benar-benar menghentikan panggilan, bukan sekadar ada."""
    import config
    from core.experiments import llm_lane

    monkeypatch.setattr(config, "LLM_LANE_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "LLM_LANE_MAX_DECISIONS_DAY", 2, raising=False)
    monkeypatch.setattr(config, "LLM_LANE_MAX_POSITIONS", 99, raising=False)
    monkeypatch.setattr(llm_lane, "_STATE", llm_lane._blank())
    monkeypatch.setattr(llm_lane, "_STATE_PATH", str(tmp_path / "s.json"))
    monkeypatch.setattr(llm_lane, "_TRADES_PATH", str(tmp_path / "t.jsonl"))
    monkeypatch.setattr(llm_lane, "_DECISIONS_PATH", str(tmp_path / "d.jsonl"))

    calls = {"n": 0}

    def fake(_f):
        calls["n"] += 1
        return {"action": "skip", "confidence": 0.1, "reason": "x"}

    monkeypatch.setattr(llm_lane, "_ask_llm", fake)
    for i in range(6):
        llm_lane.consider_entry(f"P{i}/USDT", 100.0, context={})
    assert calls["n"] == 2, f"batas harian tidak mengikat: {calls['n']} panggilan"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
