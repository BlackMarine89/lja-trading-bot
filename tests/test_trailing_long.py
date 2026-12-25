import time

import execution as ex


def _pos(entry=100.0, tp=120.0, gaya="INTRADAY"):
    p = ex.Position.__new__(ex.Position)
    for k, v in dict(pair="T/USDT", entry_price=entry, stop_loss=entry * 0.92, hard_stop_loss=entry * 0.92, take_profit=tp,
                     qty=1.0, opened_at=time.time() - 60, peak_profit_pct=0.0, profit_floor=0.0, gaya=gaya, direction="long").items():
        try:
            setattr(p, k, v)
        except Exception:
            pass
    return p


def test_lantai_mengikuti_jarak_target(monkeypatch):
    for k in ("TRAIL_ARM_FRAC_TARGET", "TRAIL_MIN_LOCK_PCT", "TRAIL_IMPAS_PCT", "TRAIL_IMPAS_PICU_PCT", "TRAIL_IMPAS_KUNCI_PCT", "TRAIL_IMPAS_KEEP",
              "TRAIL_IMPAS_PICU_PCT_SHORT", "TRAIL_IMPAS_KUNCI_PCT_SHORT", "TRAIL_IMPAS_KEEP_SHORT"):
        monkeypatch.delenv(k, raising=False)
    # target 13,5% (kasus ONDO): puncak 3,5% belum mengaktifkan trailing (arm = 40% x 13,5% = 5,4%) -> hanya lantai impas 1,5%
    assert ex.lantai_trailing(0.035, 100, 86.5, "INTRADAY", "short") == 0.015
    assert ex.lantai_trailing(0.02, 100, 86.5, "INTRADAY", "short") == 0.005         # pengaman impas: puncak >= 2,0% -> kunci +0,5%
    assert ex.lantai_trailing(0.015, 100, 86.5, "INTRADAY", "short") is None         # puncak < 2,0%: belum ada lantai
    f = ex.lantai_trailing(0.08, 100, 86.5, "INTRADAY", "short")                      # puncak 8% -> lantai 8% x 0,7 = 5,6%
    assert abs(f - 0.056) < 1e-9
    assert ex.lantai_trailing(0.06, 100, 104, "INTRADAY", "long") == max(0.06 * 0.7, 0.023)   # target dekat: arm gaya 1,8%


def test_trailing_long_tidak_ditahan_hold_minimum(monkeypatch):
    monkeypatch.setenv("TANGGA_MODE", "off")
    eng = ex.PaperExecutionEngine.__new__(ex.PaperExecutionEngine)
    p = _pos(tp=110.0)                                # target 10% -> arm 4%, impas di 3%
    f = eng._check_exit_core
    assert f(p, 101.0) in ("", None)
    f(p, 106.0)                                       # puncak 6% -> lantai max(4,2%, 2,3%) = 4,2%
    assert abs(p.profit_floor - 104.2) < 1e-6
    assert "PROFIT LOCK TRAILING" in (f(p, 104.0) or "")


def test_impas_ikut_puncak_dan_per_arah(monkeypatch):
    """21 Okt 2026: pengaman impas mengikuti puncak (maks(kunci, puncak x KEEP)) dan bisa diatur per arah (akhiran _SHORT)."""
    for k in ("TRAIL_ARM_FRAC_TARGET", "TRAIL_MIN_LOCK_PCT", "TRAIL_IMPAS_PCT", "TRAIL_IMPAS_KUNCI_PCT", "TRAIL_IMPAS_PICU_PCT_SHORT",
              "TRAIL_IMPAS_KUNCI_PCT_SHORT", "TRAIL_IMPAS_KEEP_SHORT"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("TRAIL_IMPAS_PICU_PCT", "1.0")
    monkeypatch.setenv("TRAIL_IMPAS_KEEP", "0.8")
    assert ex.lantai_trailing(0.009, 100, 110, None, "long") is None                  # di bawah pemicu 1%
    assert abs(ex.lantai_trailing(0.012, 100, 110, None, "long") - 0.0096) < 1e-12    # 80% dari puncak 1,2%
    assert ex.lantai_trailing(0.0055, 100, 110, None, "long") is None
    assert abs(ex.lantai_trailing(0.02, 100, 90, None, "short") - 0.016) < 1e-12      # short memakai setelan umum bila tanpa _SHORT
    monkeypatch.setenv("TRAIL_IMPAS_PICU_PCT_SHORT", "1.5")
    assert ex.lantai_trailing(0.012, 100, 90, None, "short") is None                  # setelan khusus short
    monkeypatch.delenv("TRAIL_IMPAS_KEEP", raising=False)
    assert ex.lantai_trailing(0.012, 100, 110, None, "long") == 0.005                 # KEEP 0 = perilaku lama (kunci tetap 0,5%)


def test_kunci_dini(monkeypatch):
    """30 Okt 2026: puncak >= TRAIL_DINI_PICU_PCT -> lantai minimal TRAIL_DINI_KUNCI_PCT; lantai lama yang lebih tinggi tetap menang."""
    import execution as ex
    monkeypatch.setenv("TRAIL_DINI_PICU_PCT", "0.3")
    monkeypatch.setenv("TRAIL_DINI_KUNCI_PCT", "0.15")
    monkeypatch.setenv("TRAIL_IMPAS_PICU_PCT", "1.0")
    monkeypatch.setenv("TRAIL_IMPAS_KUNCI_PCT", "0.5")
    monkeypatch.setenv("TRAIL_IMPAS_KEEP", "0.8")
    assert ex.lantai_trailing(0.002, 100, 110, None, "long") is None
    assert abs(ex.lantai_trailing(0.004, 100, 110, None, "long") - 0.0015) < 1e-9
    assert abs(ex.lantai_trailing(0.012, 100, 90, None, "short") - 0.0096) < 1e-9   # lantai lama 0,8 x 1,2% > 0,15%
    monkeypatch.setenv("TRAIL_DINI_PICU_PCT", "0")
    assert ex.lantai_trailing(0.004, 100, 110, None, "long") is None
