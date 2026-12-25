"""
BE trigger diukur dari stop AWAL, bukan stop berjalan — H12, 22 Sep 2026.

BUG YANG DITUTUP
════════════════════════════════════════════════════════════════════════
`update_monitor()` membaca `hard_stop_loss` — stop yang SEDANG berlaku —
lalu menamainya `initial_sl`. Namanya bilang "awal", perilakunya
"sekarang".

Begitu lapisan exit lain mengetatkan stop, `risk` mengecil, dan ambang
`be_by_r = cur_pct >= risk * BE_TRIGGER_R` ikut runtuh:

    stop berjalan   risk terbaca   BE arm pada
    97,0 (awal 3%)     0,0300       +4,50%   <- yang dimaksud
    99,0 (1%)          0,0100       +2,60%
    99,5 (0,5%)        0,0050       +1,30%
    99,8 (0,2%)        0,0020       +0,60%
    99,95 (0,05%)      0,0005       +0,20%

Umpan balik yang memperkuat diri: stop diketatkan -> R mengecil -> BE arm
lebih dini -> stop diketatkan lagi.

PERBAIKAN
────────────────────────────────────────────────────────────────────────
Pakai `asym_initial_sl` yang sudah ditulis `tag_position()` sejak entry
dan tidak pernah berubah.
"""

from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

ENTRY = 100.0
STOP_AWAL = 97.0          # risk 3%


class _Pos:
    def __init__(self, stop_berjalan: float, initial_sl: float | None = STOP_AWAL):
        self.entry_price = ENTRY
        self.pair = "TEST/USDT"
        self.direction = "long"
        self.hard_stop_loss = stop_berjalan
        self.stop_loss = stop_berjalan
        if initial_sl is not None:
            self.asym_initial_sl = initial_sl
        self.asym_be_armed = False
        self.asym_trail_armed = False
        self.asym_trail_floor = 0.0
        self.trailing_active = False
        self.trailing_stop = 0.0
        self.atr = 1.0
        self.peak_profit_pct = 0.0
        self.mfe_pct = 0.0
        self.exit_stack = "ASYM_GUARD"
        self.hold_minutes = 120.0
        self.sl_pct = 0.03
        self.strategy_name = "ASYM_GUARD"


def _be_arm_pada(stop_berjalan: float, initial_sl: float | None = STOP_AWAL) -> float | None:
    """Kenaikan (fraksi) saat BE pertama kali arm. None kalau tidak arm."""
    import config
    from core.strategy.asym_guard import update_monitor

    config.ASYM_GUARD_ENABLED = True
    for i in range(1, 6001):
        bp = i / 1000.0 / 100.0          # 0,001% .. 6%
        p = _Pos(stop_berjalan, initial_sl)
        update_monitor(p, ENTRY * (1.0 + bp))
        if p.asym_be_armed:
            return bp
    return None


# ── inti bug: stop diketatkan tidak boleh mempercepat BE ─────────────
@pytest.mark.parametrize("stop_berjalan", [97.0, 99.0, 99.5, 99.8, 99.95])
def test_be_tidak_terpengaruh_stop_yang_diketatkan(stop_berjalan):
    """
    Apa pun stop yang sedang berlaku, selama stop AWAL sama, BE harus arm
    di titik yang sama. Sebelum patch, 99,95 membuat BE arm di +0,20%.
    """
    import config

    got = _be_arm_pada(stop_berjalan)
    assert got is not None, f"BE tidak pernah arm (stop={stop_berjalan})"
    harap = float(config.ASYM_GUARD_BE_TRIGGER_PCT)
    assert got == pytest.approx(harap, abs=0.001), (
        f"stop berjalan {stop_berjalan} -> BE arm di {got*100:.3f}%, "
        f"harusnya {harap*100:.3f}%"
    )


def test_semua_stop_berjalan_memberi_titik_be_identik():
    """Sifat yang dijaga: BE tidak boleh fungsi dari stop berjalan."""
    hasil = {s: _be_arm_pada(s) for s in (97.0, 99.0, 99.5, 99.8, 99.95)}
    unik = {round(v, 5) for v in hasil.values() if v is not None}
    assert len(unik) == 1, f"BE bergeser mengikuti stop berjalan: {hasil}"


def test_be_tidak_arm_di_bawah_ambang_pengguna(monkeypatch):
    """
    BE yang arm di bawah ambang memulangkan posisi ke nol sebelum bergerak.
    """
    import config
    monkeypatch.setattr(config, "ASYM_GUARD_BE_TRIGGER_PCT", 0.015)
    for stop in (99.5, 99.8, 99.95):
        got = _be_arm_pada(stop)
        assert got is None or got >= 0.01, (
            f"BE arm di +{got*100:.3f}% (stop berjalan {stop}) — mencekik pemenang"
        )


# ── R yang dipakai harus R sesungguhnya ──────────────────────────────
def test_be_ikut_bergerak_kalau_stop_AWAL_yang_berbeda():
    """
    Kontrol: BE memang BOLEH bergeser kalau risk AWAL-nya beda — itu arti
    'R'. Yang dilarang cuma bergeser karena stop DIMUTASI setelah entry.
    Tanpa tes ini, patch yang meng-hardcode 4,5% juga akan lolos.
    """
    import config

    config.ASYM_GUARD_ENABLED = True
    be_r = float(config.ASYM_GUARD_BE_TRIGGER_R)
    be_pct = float(config.ASYM_GUARD_BE_TRIGGER_PCT)

    # risk awal 1% -> be_by_r = 1% * be_r. Kalau itu < be_by_pct, ia yang menang.
    got = _be_arm_pada(99.0, initial_sl=99.0)
    harap = min(be_pct, 0.01 * be_r)
    assert got == pytest.approx(harap, abs=0.001), (
        f"risk awal 1% -> BE di {got*100:.3f}%, harusnya {harap*100:.3f}%"
    )


def test_posisi_lama_tanpa_field_tetap_jalan():
    """
    Posisi yang dibuka sebelum patch tidak punya `asym_initial_sl`.
    Fallback ke stop berjalan harus tetap bekerja — tidak boleh crash,
    dan tidak boleh membuat posisi jadi tanpa BE sama sekali.
    """
    got = _be_arm_pada(99.8, initial_sl=None)
    assert got is not None, "posisi lama kehilangan BE sepenuhnya"


# ── field harus ikut tersimpan, kalau tidak R tak bisa diaudit ───────
def test_asym_initial_sl_ikut_direkam():
    """
    `hard_stop_loss` sudah dimutasi saat posisi ditutup. Tanpa stop AWAL
    tersimpan, 'rugi berapa R' mustahil diverifikasi setelah fakta — dan
    itulah sebabnya bug ini bertahan lama tanpa ketahuan.
    """
    from core.persistence.live_trade_ledger import AUDIT_FIELDS

    assert "asym_initial_sl" in AUDIT_FIELDS


# ════════════════════════════════════════════════════════════════════
#  H13 — state ASYM_GUARD harus selamat melewati restart
#
#  Snapshot posisi menyimpan 73 field dan TIDAK SATU PUN berawalan
#  `asym_`, termasuk `exit_stack`. Padahal `is_asym_guard_position()`
#  menilai kepemilikan HANYA dari `exit_stack`.
#
#  Akibatnya setiap restart menjatuhkan SELURUH posisi terbuka dari
#  pengelolaan ASYM_GUARD — tanpa log, tanpa error. Terverifikasi pada 8
#  posisi hidup: `asym_initial_sl` = None di semuanya.
#
#  Bentuk kegagalan yang sama seperti sebelumnya di repo ini: SISTEM
#  MENCATAT STATUS, BUKAN KENYATAAN. Config bilang ASYM_GUARD_ENABLED=1;
#  kenyataannya ia tidak memegang apa pun setelah restart pertama.
# ════════════════════════════════════════════════════════════════════

class _PosLengkap:
    entry_price = 100.0
    pair = "T/USDT"
    direction = "long"
    qty = 1.0
    real_qty = 1.0
    id = "x"
    opened_at = 1.0
    atr = 1.0
    hard_stop_loss = 99.8          # sudah diketatkan lapisan lain
    stop_loss = 99.8
    exit_stack = "ASYM_GUARD"
    asym_initial_sl = 97.0         # stop AWAL
    asym_be_armed = True
    asym_trail_armed = True
    asym_trail_floor = 101.5
    asym_catastrophe_sl = 84.0
    asym_source_strategy = "MOMENTUM_HUNTER"
    peak_profit_pct = 0.047
    mfe_pct = 0.052


def _snapshot():
    from core.persistence.live_positions_persistence import position_to_snapshot_record

    return position_to_snapshot_record(_PosLengkap(), file_mode="paper")


def _restore(rec):
    """Tiru blok pemulihan di position_recovery.py."""
    class _Q:
        pass

    q = _Q()
    es = str(rec.get("exit_stack") or "").strip()
    if es:
        q.exit_stack = es
    for f, c in (
        ("asym_initial_sl", float), ("asym_trail_floor", float),
        ("asym_catastrophe_sl", float), ("asym_be_armed", bool),
        ("asym_trail_armed", bool), ("asym_source_strategy", str),
        ("mfe_pct", float),
    ):
        v = rec.get(f)
        if v is None:
            continue
        setattr(q, f, c(v))
    return q


@pytest.mark.parametrize("field", [
    "exit_stack", "asym_initial_sl", "asym_be_armed",
    "asym_trail_armed", "asym_trail_floor", "asym_catastrophe_sl",
])
def test_field_asym_ikut_tersimpan(field):
    assert field in _snapshot(), f"{field} hilang dari snapshot — luruh tiap restart"


def test_kepemilikan_asym_selamat_melewati_restart():
    """Inti H13: sesudah simpan-muat, posisi masih milik ASYM_GUARD."""
    import config
    from core.strategy.asym_guard import is_asym_guard_position

    config.ASYM_GUARD_ENABLED = True
    assert is_asym_guard_position(_restore(_snapshot())), (
        "posisi jatuh dari pengelolaan ASYM_GUARD setelah restart"
    )


def test_stop_awal_selamat_melewati_restart():
    """Tanpa ini, H12 muncul lagi tiap restart lewat pintu belakang."""
    assert _restore(_snapshot()).asym_initial_sl == pytest.approx(97.0)


def test_be_dan_trail_armed_selamat():
    """Kalau lupa sudah armed, proteksi profit yang sudah dikunci lepas."""
    q = _restore(_snapshot())
    assert q.asym_be_armed is True
    assert q.asym_trail_armed is True
    assert q.asym_trail_floor == pytest.approx(101.5)


def test_posisi_tanpa_exit_stack_tetap_bukan_milik_asym():
    """
    Kontrol: patch ini tidak boleh membuat SEMUA posisi jadi ASYM_GUARD.
    Posisi mesin lain harus tetap di mesin lain.
    """
    import config
    from core.strategy.asym_guard import is_asym_guard_position

    config.ASYM_GUARD_ENABLED = True

    class _Lain:
        exit_stack = "LEGACY"

    assert not is_asym_guard_position(_Lain())


def test_field_belum_terisi_ditulis_None_bukan_nol():
    """
    `asym_initial_sl` = 0.0 berarti "stop awal di harga nol" — mustahil,
    dan akan membuat _risk_pct menghitung risk 100%. None = belum pernah
    direkam. Bedanya harus terjaga.
    """
    from core.persistence.live_positions_persistence import position_to_snapshot_record

    class _Kosong:
        entry_price = 100.0
        pair = "T/USDT"
        direction = "long"
        qty = 1.0
        real_qty = 1.0
        id = "y"
        opened_at = 1.0
        atr = 1.0

    rec = position_to_snapshot_record(_Kosong(), file_mode="paper")
    assert rec["asym_initial_sl"] is None
    assert rec["asym_trail_floor"] is None


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
