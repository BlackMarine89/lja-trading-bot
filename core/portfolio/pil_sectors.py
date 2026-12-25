"""PIL sector taxonomy — delegates to core.sector_map."""

from __future__ import annotations

from core.sector_map import SECTORS, base_symbol, classify_sector, resolve_sector

__all__ = ("SECTORS", "base_symbol", "classify_sector", "resolve_sector", "sector_exposure_rows", "MEME_COIN_BASES_FALLBACK")


def MEME_COIN_BASES_FALLBACK() -> frozenset[str]:
    from core.sector_map import meme_bases

    return meme_bases()


def sector_exposure_rows(
    positions: list,
    *,
    equity_quote: float = 0.0,
) -> dict[str, dict[str, float]]:
    """Return per-sector count and notional pct."""
    counts: dict[str, int] = {s: 0 for s in SECTORS}
    notionals: dict[str, float] = {s: 0.0 for s in SECTORS}
    total_n = 0.0
    for pos in positions or []:
        pair = str(getattr(pos, "pair", "") or (pos.get("pair") if isinstance(pos, dict) else "") or "")
        if not pair:
            continue
        sec = classify_sector(pair)
        counts[sec] = counts.get(sec, 0) + 1
        qty = abs(float(getattr(pos, "qty", 0) or (pos.get("qty") if isinstance(pos, dict) else 0) or 0))
        px = float(
            getattr(pos, "current_price", 0)
            or getattr(pos, "entry_price", 0)
            or (pos.get("current_price") if isinstance(pos, dict) else 0)
            or (pos.get("entry") if isinstance(pos, dict) else 0)
            or 0
        )
        n = qty * px if qty > 0 and px > 0 else 0.0
        notionals[sec] = notionals.get(sec, 0.0) + n
        total_n += n
    out: dict[str, dict[str, float]] = {}
    for sec in SECTORS:
        c = counts.get(sec, 0)
        if c <= 0:
            continue
        pct = (notionals[sec] / total_n * 100.0) if total_n > 0 else 0.0
        out[sec] = {"count": c, "notional_pct": round(pct, 1), "notional_quote": round(notionals[sec], 2)}
    return out
