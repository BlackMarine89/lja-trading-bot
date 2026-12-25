"""
Tulisan tipis tidak boleh menghapus state ASYM_GUARD — H14, 23 Sep 2026.

KENAPA INI ADA
════════════════════════════════════════════════════════════════════════
H13 (22 Sep) menambal snapshot shutdown dan saya kira selesai. Tidak.

Bukti di produksi:

    S/USDT  14:31  exit_stack=ASYM_GUARD  asym_initial_sl=0,0423793
    S/USDT  15:30  exit_stack=(kosong)    asym_initial_sl=None
            posisi TIDAK PERNAH ditutup di antara keduanya.

Dua jalur tulis menghancurkannya:

 1. `_merge_upsert_record()` punya daftar-lindung untuk field kaya, tapi
    daftar itu tidak memuat satu pun field asym.
 2. `PositionManager.save()` mengganti record lama secara UTUH, tanpa
    merge sama sekali — padahal dua dari tiga cabang pembangun record di
    dalamnya menghasilkan baris tipis tanpa field asym.

`save_position_on_open()` dipanggil SEBELUM `tag_position()` menandai
posisi, jadi ia memang menulis record yang asym-nya kosong. Itu wajar;
yang tidak wajar adalah membiarkannya menimpa.

RANTAI AKIBATNYA
────────────────────────────────────────────────────────────────────────
kehilangan exit_stack -> posisi lepas dari ASYM_GUARD di tengah jalan
-> R dihitung dari stop berjalan (H12) -> BE arm hampir di nol
-> stop 6% tidak pernah tersentuh -> LAJU STOP-OUT tidak terukur.

Laju stop-out itu satu-satunya angka yang memisahkan +13%/hari dari
-10%/hari pada simulasi. Selama bocor, angka itu mustahil didapat —
berapa lama pun bot dijalankan.

ATURANNYA
────────────────────────────────────────────────────────────────────────
Kosong / None / 0 pada record baru berarti "TIDAK TAHU", bukan "HAPUS".
"""

from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _kaya() -> dict:
    """Record yang sudah membawa state ASYM_GUARD lengkap."""
    return {
        "id": "p1",
        "pair": "S/USDT",
        "entry_price": 0.0437,
        "qty": 100.0,
        "stop_loss": 0.0430,
        "take_profit": 0.0874,
        "atr": 0.0004,
        "exit_stack": "ASYM_GUARD",
        "asym_initial_sl": 0.0423793,
        "asym_trail_floor": 0.0441,
        "asym_catastrophe_sl": 0.0402,
        "asym_be_armed": True,
        "asym_trail_armed": True,
        "asym_source_strategy": "MOMENTUM_HUNTER",
    }


def _tipis() -> dict:
    """Persis bentuk yang ditulis save_position_on_open sebelum tag_position."""
    return {
        "id": "p1",
        "pair": "S/USDT",
        "entry_price": 0.0437,
        "qty": 100.0,
        "stop_loss": 0.0430,
        "take_profit": 0.0874,
        "atr": 0.0004,
        "strategy_name": "MOMENTUM_HUNTER",
    }


def _merge(prev, new):
    from core.recovery.position_recovery import _merge_upsert_record

    return _merge_upsert_record(prev, new)


# ── inti H14 ─────────────────────────────────────────────────────────
@pytest.mark.parametrize("field,harap", [
    ("exit_stack", "ASYM_GUARD"),
    ("asym_initial_sl", 0.0423793),
    ("asym_trail_floor", 0.0441),
    ("asym_catastrophe_sl", 0.0402),
    ("asym_source_strategy", "MOMENTUM_HUNTER"),
])
def test_tulisan_tipis_tidak_menghapus_field_asym(field, harap):
    hasil = _merge(_kaya(), _tipis())
    assert hasil.get(field) == harap, (
        f"{field} hilang saat record tipis ditulis — persis kasus S/USDT"
    )


@pytest.mark.parametrize("flag", ["asym_be_armed", "asym_trail_armed"])
def test_flag_armed_tidak_boleh_turun(flag):
    """
    Lupa bahwa BE sudah armed = proteksi profit yang sudah dikunci
    terlepas diam-diam. Flag hanya boleh naik.
    """
    assert _merge(_kaya(), _tipis()).get(flag) is True


def test_kepemilikan_asym_bertahan_setelah_merge():
    import config
    from core.strategy.asym_guard import is_asym_guard_position

    config.ASYM_GUARD_ENABLED = True

    class _P:
        pass

    p = _P()
    for k, v in _merge(_kaya(), _tipis()).items():
        setattr(p, k, v)
    assert is_asym_guard_position(p)


# ── kontrol: merge tidak boleh jadi "lama selalu menang" ─────────────
def test_nilai_baru_yang_bermakna_tetap_menang():
    """
    Kalau record baru MEMBAWA nilai asym yang sah, itu yang dipakai.
    Tanpa tes ini, patch yang sekadar 'selalu pertahankan yang lama'
    juga akan lolos — dan itu membekukan state.
    """
    baru = dict(_tipis())
    baru["asym_initial_sl"] = 0.0399
    baru["exit_stack"] = "LEGACY"
    hasil = _merge(_kaya(), baru)
    assert hasil["asym_initial_sl"] == 0.0399
    assert hasil["exit_stack"] == "LEGACY"


def test_field_non_asym_tetap_terupdate():
    """Merge tidak boleh memblokir update biasa."""
    baru = dict(_tipis())
    baru["stop_loss"] = 0.0435
    assert _merge(_kaya(), baru)["stop_loss"] == 0.0435


def test_posisi_yang_memang_belum_punya_state_tidak_dikarang():
    """Tidak ada nilai yang diada-adakan untuk posisi yang memang polos."""
    hasil = _merge(_tipis(), _tipis())
    assert not hasil.get("exit_stack")
    assert hasil.get("asym_initial_sl") in (None, 0, 0.0)


# ── jalur kedua: PositionManager.save() ──────────────────────────────
def test_position_manager_save_memakai_merge(tmp_path, monkeypatch):
    """
    Cabang `dict` dan `else` di save() menghasilkan baris tipis. Dulu
    upsert-nya mengganti utuh; sekarang harus merge.
    """
    from core.execution import position_manager as pm

    f = tmp_path / "paper_positions.json"
    monkeypatch.setattr(pm, "_PAPER_POSITIONS_FILE", str(f))

    mgr = pm.PositionRegistry(mode="paper")
    monkeypatch.setattr(mgr, "_file", str(f), raising=False)
    monkeypatch.setattr(mgr, "_load_raw", lambda: [_kaya()], raising=False)

    ditulis: list = []
    monkeypatch.setattr(mgr, "_write_raw", lambda recs: ditulis.append(recs), raising=False)

    mgr.save(_tipis())

    assert ditulis, "save() tidak menulis apa pun"
    row = next(r for r in ditulis[-1] if r.get("id") == "p1")
    assert row.get("exit_stack") == "ASYM_GUARD", "save() masih menimpa utuh"
    assert row.get("asym_initial_sl") == 0.0423793


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
