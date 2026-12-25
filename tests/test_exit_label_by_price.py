"""
Label exit ditentukan HARGA, bukan flag — A4-3 (21 Sep 2026).

Bug yang ditutup: `check_exit` mengembalikan BE_STOP/TRAIL_STOP semata
karena flag `asym_be_armed`/`asym_trail_armed` pernah menyala, tanpa
melihat harga keluar. Posisi yang sempat meng-arm BE lalu jatuh menembus
stop asli tetap dilabeli BE_STOP.

Konsekuensinya bukan kosmetik: `live_min_notional_gate` SENGAJA
mengecualikan BE_STOP & TRAILING_STOP dari cooldown 2 jam karena dianggap
exit profit. Jadi stop-loss yang salah label lolos cooldown, dan bot bebas
masuk lagi ke pair yang baru menjatuhkannya.
"""

from __future__ import annotations

import pytest


class _Pos:
    """Posisi minimal untuk menguji pelabelan."""

    def __init__(self, entry: float, **kw):
        self.entry_price = entry
        self.pair = "TEST/USDT"
        self.direction = "long"
        self.hard_stop_loss = kw.get("hard_stop", entry * 0.97)
        self.asym_be_armed = kw.get("be_armed", False)
        self.asym_trail_armed = kw.get("trail_armed", False)
        self.asym_trail_floor = kw.get("trail_floor", 0.0)
        self.trailing_active = False
        self.trailing_stop = 0.0
        self.strategy_name = "ASYM_GUARD"
        # check_exit() memerlukan ini:
        self.exit_stack = "ASYM_GUARD"      # is_asym_guard_position()
        self.hold_minutes = 120.0           # lewati penjaga MIN_HOLD 60 detik
        self.sl_pct = 0.03
        for k, v in kw.items():
            if not hasattr(self, k):
                setattr(self, k, v)


def _label(pos, current):
    import config
    from core.strategy.asym_guard import check_exit

    # gerbang enabled() di is_asym_guard_position()
    config.ASYM_GUARD_ENABLED = True

    try:
        r = check_exit(pos, current)
    except TypeError:
        r = check_exit(pos, current, None)
    return r if isinstance(r, str) else (r or [""])[0]


def test_be_armed_tapi_rugi_besar_bukan_BE_STOP():
    """Inti bugnya: BE pernah armed, harga jatuh 2,4% -> ini stop RUGI."""
    pos = _Pos(0.0405591, be_armed=True, hard_stop=0.0396)
    label = _label(pos, 0.0395927)
    assert label != "BE_STOP", f"stop rugi -2,4% masih dilabeli {label}"
    assert "STOP" in label.upper()


def test_trail_armed_tapi_rugi_bukan_TRAIL_STOP():
    pos = _Pos(100.0, trail_armed=True, trail_floor=97.0, hard_stop=97.0)
    label = _label(pos, 96.5)
    assert label != "TRAIL_STOP", f"stop rugi masih dilabeli {label}"


@pytest.mark.parametrize("stop,label", [(100.15, "TRAIL_STOP"), (100.0, "TRAIL_STOP"), (99.9, "INITIAL_STOP")])
def test_label_mengikuti_letak_stop_terhadap_entry(stop, label):
    """BE_STOP sudah dihapus: stop di atas entry berarti kunci untung, di bawahnya berarti stop awal."""
    pos = _Pos(100.0, be_armed=True, hard_stop=stop)
    pos.asym_initial_sl = 97.0
    assert _label(pos, stop) == label


def test_tepat_di_luar_toleransi_jadi_stop_rugi():
    """-0,3% sudah di luar fee -> stop rugi sungguhan."""
    pos = _Pos(100.0, be_armed=True, hard_stop=99.7)
    assert _label(pos, 99.7) != "BE_STOP"


def test_trail_sejati_di_profit_tetap_TRAIL_STOP():
    pos = _Pos(100.0, hard_stop=97.0)
    assert _label(pos, 103.0) == ""            # puncak: lantai ikut naik
    assert _label(pos, 101.0) == "TRAIL_STOP"


def test_belum_kena_stop_tidak_keluar():
    pos = _Pos(100.0, be_armed=True, hard_stop=97.0)
    assert _label(pos, 101.0) == ""


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
