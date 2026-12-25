"""Batas stop loss dan target yang disetel pengguna harus dihormati apply_entry_stops()."""
from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


@pytest.fixture(autouse=True)
def _setelan(monkeypatch):
    import config
    for nama, nilai in {"ASYM_GUARD_MIN_STOP_PCT": 0.06, "ASYM_GUARD_MAX_STOP_PCT": 0.08, "ASYM_GUARD_STOP_ATR_MULT": 3.0,
                        "ASYM_GUARD_TP_PLACEHOLDER_PCT": 1.0}.items():
        monkeypatch.setattr(config, nama, nilai)


class _Sig:
    """Sinyal minimal untuk apply_entry_stops()."""

    def __init__(self, entry: float, atr: float, pair: str = "BTC/USDT"):
        self.entry = entry
        self.atr = atr
        self.pair = pair
        self.stop_loss = 0.0
        self.take_profit = 0.0
        self.strategy_name = "MOMENTUM_HUNTER"


def _stops(atr_pct: float, entry: float = 100.0) -> tuple[float, float]:
    """Return (sl_pct, tp_pct) dalam persen."""
    from core.strategy.asym_guard import apply_entry_stops

    s = _Sig(entry, entry * atr_pct / 100.0)
    apply_entry_stops(s)
    return (entry - s.stop_loss) / entry * 100.0, (s.take_profit - entry) / entry * 100.0


# ── SL: dasar 6%, plafon 8% ──────────────────────────────────────────
@pytest.mark.parametrize("atr_pct", [0.1, 0.5, 1.0, 2.0])
def test_atr_kecil_dapat_sl_dasar_6pct(atr_pct):
    """ATR kecil tidak boleh menghasilkan stop sempit lagi."""
    sl, _ = _stops(atr_pct)
    assert sl == pytest.approx(6.0, abs=0.05), f"ATR {atr_pct}% -> SL {sl:.3f}%"


@pytest.mark.parametrize("atr_pct", [4.0, 6.0, 8.0, 20.0])
def test_atr_besar_dibatasi_plafon_8pct(atr_pct):
    """Plafon keras: rugi per trade tidak boleh melewati 8%."""
    sl, _ = _stops(atr_pct)
    assert sl == pytest.approx(8.0, abs=0.05), f"ATR {atr_pct}% -> SL {sl:.3f}%"


@pytest.mark.parametrize("atr_pct", [0.1, 1.0, 2.5, 4.0, 8.0, 50.0])
def test_sl_selalu_dalam_rentang_6_sampai_8(atr_pct):
    """Tidak ada ATR yang boleh menembus rentang ini, sekstrem apa pun."""
    sl, _ = _stops(atr_pct)
    assert 5.95 <= sl <= 8.05, f"ATR {atr_pct}% -> SL {sl:.3f}% di luar 6-8%"


def test_tidak_ada_sl_terkunci_di_3_persen():
    """Lantai 3% yang lama tidak boleh kembali."""
    for atr_pct in (0.2, 0.5, 1.0, 1.5, 2.0, 3.0):
        sl, _ = _stops(atr_pct)
        assert abs(sl - 3.0) > 0.5, f"SL kembali ke lantai 3% (ATR {atr_pct}%)"


# ── TP: tak terbatas ─────────────────────────────────────────────────
@pytest.mark.parametrize("atr_pct", [0.5, 2.0, 4.0, 8.0])
def test_tp_efektif_tak_terbatas(atr_pct):
    """Target harus cukup jauh supaya bukan ia yang memotong posisi."""
    _, tp = _stops(atr_pct)
    assert tp >= 50.0, f"TP hanya +{tp:.2f}% — masih bisa memotong pemenang"


def test_tidak_ada_tp_terkunci_di_5_9_persen():
    """Placeholder 6% yang lama tidak boleh kembali."""
    for atr_pct in (0.5, 1.0, 2.0, 4.0):
        _, tp = _stops(atr_pct)
        assert tp > 20.0, f"TP kembali ke placeholder sempit (+{tp:.2f}%)"


def test_tp_tetap_harga_valid_bukan_infinity():
    """
    EXCHANGE_SLTP_ENABLED=1 mengirim TP sungguhan ke bursa. inf/NaN atau
    angka absurd akan ditolak exchange — 'tak terbatas' harus tetap
    berupa harga yang bisa dipasang.
    """
    import math

    from core.strategy.asym_guard import apply_entry_stops

    s = _Sig(100.0, 2.0)
    apply_entry_stops(s)
    assert math.isfinite(s.take_profit)
    assert 0 < s.take_profit < 1e7


# ── kelas yang SENGAJA dikecualikan ──────────────────────────────────
@pytest.mark.parametrize("nama,batas", [
    ("STABLECOIN_MAX_SL_PCT", 0.02),
    ("EQUITY_MAX_SL_PCT", 0.03),
])
def test_stablecoin_dan_equity_tidak_ikut_melebar(nama, batas):
    """
    Kelas ini bergerak ~0,1%/hari. SL 6% di USDC bukan 'stop lebar' — ia
    stop yang tidak akan pernah kena, artinya posisi tanpa proteksi.
    Aturan 6/8 berlaku untuk kripto volatil, bukan semua yang berharga.
    """
    import config

    v = float(getattr(config, nama))
    assert v <= batas, f"{nama}={v} ikut melebar — seharusnya dikecualikan"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
