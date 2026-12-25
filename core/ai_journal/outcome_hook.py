"""
Jembatan: posisi yang tutup -> hasil yang menempel pada kandidatnya.

KENAPA MODUL INI ADA
══════════════════════════════════════════════════════════════════════
`AIJournal.on_outcome()` sudah ditulis sejak awal, lengkap dengan
penyimpanannya. Tapi sampai 27 Sep 2026 TIDAK ADA satu baris pun di kode
produksi yang memanggilnya. Hasilnya: 30.636 kandidat tercatat di
data/ai_journal/candidates.jsonl, semuanya dengan

    "outcome": null, "label": null

Itu sebabnya Hermes tidak bisa belajar. Bukan karena modelnya kurang
pintar — karena tidak ada satu pun yang pernah memberitahunya apakah ia
benar. Sistem yang tidak pernah menerima umpan balik tidak bisa belajar,
sebagus apa pun penalarannya.

SIFAT: murni pencatatan. Tidak pernah melempar ke pemanggil, tidak
mengubah posisi, tidak mempengaruhi keputusan exit mana pun. Kegagalan di
sini tidak boleh menyentuh jalur uang.
"""
from __future__ import annotations

import logging
from typing import Any, Optional

log = logging.getLogger(__name__)


def _angka(v: Any) -> Optional[float]:
    try:
        f = float(v)
    except Exception:
        return None
    if f != f or f in (float("inf"), float("-inf")):   # NaN / inf
        return None
    return f


def catat_hasil(pos: Any, *, pnl_quote: Any = None, exit_reason: str = "") -> bool:
    """
    Sambungkan posisi yang baru tutup ke kandidat asalnya.

    `pos.candidate_id` ditempelkan di main.py tepat setelah open_position.
    Posisi tanpa candidate_id (pemulihan wallet, grid, posisi warisan
    sebelum patch ini) dilewati diam-diam — itu bukan error, memang tidak
    ada kandidat yang bisa disambungkan.

    Mengembalikan True kalau hasilnya benar-benar tercatat.
    """
    try:
        cid = str(getattr(pos, "candidate_id", "") or "").strip()
        if not cid:
            return False

        from core.ai_journal import get_ai_journal

        aj = get_ai_journal()
        if not aj.enabled:
            return False

        pnl_pct = _angka(getattr(pos, "unrealized_pnl_pct", None))
        if pnl_pct is None:
            # Hitung dari harga kalau persennya tidak tersedia.
            entry = _angka(getattr(pos, "entry_price", None))
            exit_p = _angka(getattr(pos, "exit_price", None)) or _angka(
                getattr(pos, "current_price", None)
            )
            if entry and exit_p and entry > 0:
                pnl_pct = (exit_p - entry) / entry * 100.0

        hold_s = None
        dibuka = _angka(getattr(pos, "opened_at", None))
        ditutup = _angka(getattr(pos, "closed_at", None))
        if dibuka and ditutup and ditutup >= dibuka:
            hold_s = ditutup - dibuka

        return aj.on_outcome(
            candidate_id=cid,
            pnl_pct=pnl_pct,
            exit_reason=str(exit_reason or getattr(pos, "exit_reason", "") or ""),
            exit_reason_raw=str(getattr(pos, "exit_reason_raw", "") or ""),
            hold_seconds=hold_s,
            extra={
                "pair": str(getattr(pos, "pair", "") or ""),
                "pnl_quote": _angka(pnl_quote),
                "strategy_name": str(getattr(pos, "strategy_name", "") or ""),
                "position_type": str(getattr(pos, "position_type", "") or ""),
            },
        )
    except Exception:
        # Jurnal TIDAK BOLEH menjatuhkan penutupan posisi.
        log.debug("ai_journal catat_hasil dilewati", exc_info=True)
        return False
