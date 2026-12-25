"""
CATATAN JARVIS (2026-09-16): modul ini SENGAJA BELUM DISAMBUNGKAN.
apply_risk_cap() tidak dipanggil dari mana pun. Alasannya dua:
  1. Pada ukuran posisi bawaan, plafon 1% tidak akan pernah mengikat
     -> nol efek.
  2. Arah kerja kita justru MENAIKKAN utilisasi modal; menambah pemotong
     ukuran sebelum ada bukti edge hanya menambah lapisan yang mengikat
     diam-diam (pola yang sudah 3x menggigit kita: pair-bans, breadth
     gate, hybrid slots).
Sambungkan hanya kalau alokasi per posisi dinaikkan jauh ATAU stop bisa
sangat rapat (<1%).

Adapter: apply risk-based sizing to the engine's sizing paths.

Wiring policy: this module only ever REDUCES a size. It is deliberately a
post-processing step on top of the existing allocation logic so that:

  • existing sizing behaviour is untouched when risk sizing is off
  • enabling it cannot inflate exposure or bypass any existing gate
  • every intervention is logged with the numbers that caused it

Call ``apply_risk_cap(...)`` immediately before an order's quantity/notional
is finalised. It returns the (possibly reduced) notional plus an audit dict.
"""

from __future__ import annotations

import logging
from typing import Any

from core.risk import risk_based_sizing as R

log = logging.getLogger(__name__)


def apply_risk_cap(
    *,
    notional_quote: float,
    equity_quote: float,
    entry: float,
    stop_loss: float,
    confidence_mult: float = 1.0,
    pair: str = "",
    context: str = "",
) -> tuple[float, dict[str, Any]]:
    """
    Return ``(final_notional, audit)``.

    ``final_notional`` is guaranteed ``<= notional_quote``. On any failure the
    original notional is returned unchanged — sizing must never be blocked by
    a bug in the risk cap.
    """
    try:
        if not R.enabled():
            return float(notional_quote or 0), {"applied": False, "reason": "disabled"}

        res = R.reconcile(
            allocation_notional=notional_quote,
            equity=equity_quote,
            entry=entry,
            stop_loss=stop_loss,
            confidence_mult=confidence_mult,
            pair=pair,
        )
        final = float(res.get("final_notional") or notional_quote or 0)

        # Defence in depth: never enlarge, whatever the calculation said.
        if final > float(notional_quote or 0):
            log.warning(
                "[RISK_SIZING] %s %s produced larger size (%.4f > %.4f) — "
                "ignoring, this is a bug",
                context or "entry",
                pair,
                final,
                notional_quote,
            )
            final = float(notional_quote or 0)
            res["capped"] = False
            res["reason"] = "blocked_enlargement"

        if res.get("capped"):
            log.info(
                "[RISK_SIZING] %s pair=%s notional %.4f -> %.4f (-%.1f%%) | "
                "stop=%.2f%% risk=%.2f%% mode=%s",
                context or "entry",
                pair,
                float(notional_quote or 0),
                final,
                float(res.get("reduction_pct") or 0.0),
                float(res.get("risk", {}).get("stop_pct") or 0.0),
                float(res.get("risk", {}).get("risk_pct") or 0.0),
                R.mode(),
            )

        return final, res
    except Exception:
        log.debug("[RISK_SIZING] apply failed — size unchanged", exc_info=True)
        return float(notional_quote or 0), {"applied": False, "reason": "exception"}


def risk_pct_for_signal(signal: Any, equity_quote: float) -> dict[str, Any]:
    """
    Diagnostic view of what risk sizing *would* do for a signal, without
    changing anything. Used by the doctor CLI and the dashboard.
    """
    try:
        entry = float(getattr(signal, "entry", 0) or 0)
        sl = float(getattr(signal, "stop_loss", 0) or 0)
        rq = R.compute_risk_qty(
            equity=equity_quote,
            entry=entry,
            stop_loss=sl,
            confidence_mult=1.0,
        )
        out = dict(rq)
        out["mode"] = R.mode()
        out["enabled"] = R.enabled()
        if rq.get("ok"):
            out["risk_notional"] = rq["qty"] * entry
        return out
    except Exception:
        return {"ok": False, "reason": "exception"}
