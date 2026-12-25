"""
News scoring engines — sector sentiment, narrative momentum, macro risk,
institutional flow, and advisory confidence modifier (max ±15%).
"""

from __future__ import annotations

import logging
import re
import time
from typing import Any, Optional

import config

log = logging.getLogger(__name__)

_SENTIMENT_VAL = {"BULLISH": 1.0, "NEUTRAL": 0.0, "BEARISH": -1.0}
_IMPACT_W = {"LOW": 0.5, "MEDIUM": 1.0, "HIGH": 2.0, "CRITICAL": 3.0}
_TREND_LABELS = ("RISING", "STABLE", "FALLING")
_NARRATIVE_STRENGTH = ("VERY_WEAK", "WEAK", "NEUTRAL", "STRONG", "VERY_STRONG")
_FLOW_LABELS = (
    "STRONG_INFLOW",
    "MODERATE_INFLOW",
    "NEUTRAL",
    "MODERATE_OUTFLOW",
    "STRONG_OUTFLOW",
)


def _f(v: Any, d: float = 0.0) -> float:
    try:
        return float(v) if v is not None else d
    except (TypeError, ValueError):
        return d


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def _max_conf_pct() -> float:
    return float(getattr(config, "NEWS_INTELLIGENCE_CONFIDENCE_MAX_PCT", 0.15) or 0.15)


def _news_sentiment_component(items: list[dict[str, Any]], sector: str) -> float:
    score = 0.0
    weight = 0.0
    for it in items:
        sectors = it.get("sectors") or []
        if sector not in sectors:
            continue
        w = _IMPACT_W.get(str(it.get("impact") or "LOW"), 0.5)
        score += _SENTIMENT_VAL.get(str(it.get("sentiment") or "NEUTRAL"), 0.0) * w * 25
        weight += w
    if weight <= 0:
        return 0.0
    return _clamp(score / weight, -25.0, 25.0)


def compute_sector_scores(
    items: list[dict[str, Any]],
    ctx: dict[str, Any],
) -> dict[str, Any]:
    """
    sector_score = news_sentiment + volume_expansion + leader_strength + breadth
    Range per sector: -100 to +100
    """
    sr = ctx.get("sector_rotation") or {}
    strength_map = dict(sr.get("strength_by_sector") or sr.get("sectors") or {})
    breadth = _f(ctx.get("breadth_ratio"), 0.5)

    sectors_seen: set[str] = set()
    for it in items:
        for s in it.get("sectors") or []:
            sectors_seen.add(str(s))

    for s in ("AI", "LAYER1", "LAYER2", "DEFI", "RWA", "MEME", "GAMING", "INFRASTRUCTURE"):
        sectors_seen.add(s)

    scores: dict[str, float] = {}
    trends: dict[str, str] = {}
    heatmap: list[dict[str, Any]] = []

    for sector in sorted(sectors_seen):
        news_comp = _news_sentiment_component(items, sector)
        # Map internal L1/L2 keys from sector_rotation
        rot_key = sector.replace("LAYER1", "L1").replace("LAYER2", "L2").replace("INFRASTRUCTURE", "INFRA")
        rot_strength = _f(strength_map.get(rot_key) or strength_map.get(sector), 0.5)
        volume_exp = (rot_strength - 0.5) * 50.0
        leader_strength = (rot_strength - 0.45) * 40.0
        breadth_comp = (breadth - 0.35) * 30.0
        total = _clamp(news_comp + volume_exp + leader_strength + breadth_comp, -100.0, 100.0)
        scores[sector] = round(total, 1)
        if total >= 15:
            trends[sector] = "RISING"
        elif total <= -15:
            trends[sector] = "FALLING"
        else:
            trends[sector] = "STABLE"
        arrow = {"RISING": "↑", "STABLE": "→", "FALLING": "↓"}.get(trends[sector], "→")
        heatmap.append({"sector": sector, "score": scores[sector], "trend": trends[sector], "arrow": arrow})

    heatmap.sort(key=lambda x: -float(x.get("score") or 0))
    return {"scores": scores, "trends": trends, "heatmap": heatmap}


def compute_narrative_momentum(
    items: list[dict[str, Any]],
    prior_state: dict[str, Any],
) -> dict[str, Any]:
    """Track mention frequency, velocity, acceleration per narrative label."""
    now = time.time()
    window_h = float(getattr(config, "NEWS_NARRATIVE_WINDOW_H", 24) or 24)
    prev = prior_state.get("narrative_momentum") if isinstance(prior_state.get("narrative_momentum"), dict) else {}

    counts: dict[str, int] = {}
    for it in items:
        age_h = (now - _f(it.get("published_at") or it.get("collected_at"), now)) / 3600.0
        if age_h > window_h:
            continue
        for label in _narrative_labels(it):
            counts[label] = counts.get(label, 0) + 1

    out: dict[str, Any] = {}
    for label, count in counts.items():
        prev_row = prev.get(label) if isinstance(prev.get(label), dict) else {}
        prev_count = int(prev_row.get("mention_count") or 0)
        prev_vel = _f(prev_row.get("mention_velocity"))
        velocity = count / max(window_h, 1.0)
        acceleration = velocity - prev_vel
        strength = _narrative_strength(count, velocity, acceleration)
        trend = "RISING" if acceleration > 0.05 else "FALLING" if acceleration < -0.05 else "STABLE"
        out[label] = {
            "mention_count": count,
            "mention_velocity": round(velocity, 4),
            "mention_acceleration": round(acceleration, 4),
            "strength": strength,
            "trend": trend,
        }

    # Emerging: high acceleration, previously weak
    emerging = [
        k
        for k, v in out.items()
        if _f(v.get("mention_acceleration")) > 0.08 and str(v.get("strength")) in ("STRONG", "VERY_STRONG")
    ]
    return {"narratives": out, "emerging": emerging[:5]}


def _narrative_labels(item: dict[str, Any]) -> list[str]:
    labels = list(item.get("sectors") or [])
    text = str(item.get("title") or "").lower()
    if "solana" in text and "SOLANA_ECOSYSTEM" not in labels:
        labels.append("SOLANA_ECOSYSTEM")
    if "tokeniz" in text and "TOKENIZATION" not in labels:
        labels.append("TOKENIZATION")
    if not labels:
        cat = str(item.get("category") or "NARRATIVE")
        labels.append(cat)
    return labels


def _narrative_strength(count: int, velocity: float, acceleration: float) -> str:
    score = count * 0.4 + velocity * 8.0 + acceleration * 12.0
    if score >= 8:
        return "VERY_STRONG"
    if score >= 5:
        return "STRONG"
    if score >= 2:
        return "NEUTRAL"
    if score >= 0.5:
        return "WEAK"
    return "VERY_WEAK"


def compute_macro_risk(items: list[dict[str, Any]], ctx: dict[str, Any]) -> dict[str, Any]:
    """macro_risk_score 0-100, levels GREEN/YELLOW/ORANGE/RED."""
    score = 15.0
    next_event = ""
    event_ts = 0.0
    hours_until: Optional[float] = None
    event_window = False
    high_impact = False

    try:
        from core.ops.fed_macro_calendar import macro_snapshot

        snap = macro_snapshot()
        if snap.get("enabled"):
            next_event = str(snap.get("event_label") or snap.get("event_id") or "FOMC")
            event_ts = _f(snap.get("event_ts"))
            hours_until = snap.get("hours_until")
            if snap.get("active") or snap.get("upcoming"):
                event_window = True
                score += 25.0
            if str(snap.get("phase") or "") in ("pre", "live"):
                score += 20.0
                high_impact = True
    except Exception:
        pass

    macro_items = [i for i in items if str(i.get("category")) == "MACRO"]
    # PATCH-3: risiko = kondisi TERKINI, bukan akumulasi seluruh file.
    # Ambil maksimum 40 item MACRO terakhir. Sebelumnya loop ini menelan
    # seluruh items (pernah >58.000 baris), sehingga skor selalu mentok 100
    # (RED) dan macro_confidence_penalty menekan semua pair sebesar -0.10
    # secara KONSTAN. Terbukti: RED di 100% decision_trace (75/75).
    _macro_recent = macro_items[-40:] if len(macro_items) > 40 else macro_items
    _item_contrib = 0.0
    _ITEM_CONTRIB_CAP = 45.0     # batas total kontribusi item (skala 0-100)
    _TITLE_SCAN_MAX = 40
    for _idx, it in enumerate(reversed(_macro_recent)):
        # bobot meluruh: item terbaru paling berpengaruh
        _w = 1.0 if _idx < 10 else (0.5 if _idx < 25 else 0.25)
        imp = str(it.get("impact") or "LOW")
        if imp == "CRITICAL":
            _item_contrib += 18.0 * _w
            high_impact = True
        elif imp == "HIGH":
            _item_contrib += 10.0 * _w
        if str(it.get("sentiment")) == "BEARISH":
            _item_contrib += 6.0 * _w
        if _item_contrib >= _ITEM_CONTRIB_CAP:
            _item_contrib = _ITEM_CONTRIB_CAP
    # tambahan non-linear: satu CRITICAL terbaru tetap berarti, tapi
    # tumpukan puluhan CRITICAL lama tidak lagi mendorong ke RED.
    score += _item_contrib
    for it in _macro_recent[:_TITLE_SCAN_MAX]:
        title = str(it.get("title") or "").lower()
        for evt in ("cpi", "nfp", "fomc", "gdp", "ppi", "rate decision"):
            if evt in title and not next_event:
                next_event = evt.upper()
                break
        if next_event:
            break

    score = _clamp(score, 0.0, 100.0)
    if score >= 75:
        level = "RED"
    elif score >= 55:
        level = "ORANGE"
    elif score >= 35:
        level = "YELLOW"
    else:
        level = "GREEN"

    time_remaining = ""
    if hours_until is not None:
        h = float(hours_until)
        if h > 0:
            hrs = int(h)
            mins = int((h - hrs) * 60)
            time_remaining = f"{hrs}h {mins}m"

    return {
        "macro_risk_score": round(score, 1),
        "risk_level": level,
        "next_event": next_event or "—",
        "event_ts": event_ts,
        "hours_until": hours_until,
        "time_remaining": time_remaining,
        "high_impact_event": high_impact,
        "event_window_active": event_window,
        "macro_label": _macro_label(score),
    }


def _macro_label(score: float) -> str:
    if score >= 75:
        return "Elevated"
    if score >= 55:
        return "Cautious"
    if score >= 35:
        return "Neutral"
    return "Calm"


def _parse_flow_usd(text: str) -> Optional[float]:
    m = re.search(r"([\d][\d,.]*)\s*(b|m|bn|million|billion)?", text, re.I)
    if not m:
        return None
    raw = m.group(1).replace(",", "").strip()
    if not raw:
        return None
    try:
        val = float(raw)
    except ValueError:
        return None
    unit = (m.group(2) or "").lower()
    if unit in ("b", "bn", "billion"):
        val *= 1_000_000_000
    elif unit in ("m", "million"):
        val *= 1_000_000
    return val


def compute_institutional_flow(
    items: list[dict[str, Any]],
    ctx: dict[str, Any],
) -> dict[str, Any]:
    """institutional_flow_score -100 to +100 from ETF/OI/liquidation headlines."""
    etf_net = 0.0
    oi_delta = 0.0
    liq_net = 0.0
    etf_display = "—"
    oi_display = "—"
    liq_display = "—"

    for it in items:
        if str(it.get("category")) not in ("ETF", "MACRO", "NARRATIVE", "EXCHANGE"):
            continue
        text = f"{it.get('title')} {it.get('summary')}".lower()
        sent = _SENTIMENT_VAL.get(str(it.get("sentiment") or "NEUTRAL"), 0.0)
        w = _IMPACT_W.get(str(it.get("impact") or "MEDIUM"), 1.0)

        if "etf" in text:
            amt = _parse_flow_usd(text)
            sign = 1.0 if any(x in text for x in ("inflow", "inflows", "buy", "demand")) else -1.0
            if "outflow" in text:
                sign = -1.0
            if amt:
                etf_net += sign * amt / 1_000_000.0
            else:
                etf_net += sent * 50.0 * w
        if "open interest" in text or "oi " in text:
            pct_m = re.search(r"([\d.]+)\s*%", text)
            if pct_m:
                oi_delta += float(pct_m.group(1)) * sent
            else:
                oi_delta += sent * 3.0 * w
        if "liquidat" in text:
            amt = _parse_flow_usd(text)
            if amt:
                liq_net -= amt / 1_000_000.0
            else:
                liq_net -= abs(sent) * 40.0 * w

    flow_score = _clamp(etf_net * 0.4 + oi_delta * 4.0 + liq_net * 0.3, -100.0, 100.0)

    if etf_net != 0:
        etf_display = f"{'+' if etf_net > 0 else ''}{etf_net:.0f}M"
    if oi_delta != 0:
        oi_display = f"{'+' if oi_delta > 0 else ''}{oi_delta:.1f}%"
    if liq_net != 0:
        liq_display = f"{liq_net:.0f}M"

    if flow_score >= 40:
        bias = "BULLISH"
        label = "STRONG_INFLOW"
    elif flow_score >= 15:
        bias = "BULLISH"
        label = "MODERATE_INFLOW"
    elif flow_score <= -40:
        bias = "BEARISH"
        label = "STRONG_OUTFLOW"
    elif flow_score <= -15:
        bias = "BEARISH"
        label = "MODERATE_OUTFLOW"
    else:
        bias = "NEUTRAL"
        label = "NEUTRAL"

    return {
        "institutional_flow_score": round(flow_score, 1),
        "interpretation": label,
        "bias": bias,
        "etf_flow": etf_display,
        "open_interest": oi_display,
        "liquidations": liq_display,
    }


def _pair_sector(pair: str) -> str:
    try:
        from core.sector_map import resolve_sector

        raw = str(resolve_sector(pair) or "OTHER")
        mapping = {
            "L1": "LAYER1",
            "L2": "LAYER2",
            "INFRA": "INFRASTRUCTURE",
            "REAL_WORLD_ASSETS": "RWA",
        }
        return mapping.get(raw, raw)
    except Exception:
        return "OTHER"


def news_confidence_adjustment(
    base_score: float,
    *,
    pair: str,
    engine: Any = None,
) -> tuple[float, dict[str, Any]]:
    """
    Advisory confidence modifier — max ±15% of base_score.
    Never creates trades; only nudges final_edge / live score context.
    """
    if not bool(getattr(config, "NEWS_INTELLIGENCE_ENABLED", True)):
        return base_score, {"enabled": False}
    if base_score <= 0:
        return base_score, {"enabled": True, "skipped": "zero_base"}

    state: dict[str, Any] = {}
    if engine is not None:
        state = dict(getattr(engine, "_news_intelligence", {}) or {})
    if not state:
        try:
            from core.news_intelligence.news_cache import load_state

            state = load_state()
        except Exception:
            state = {}

    max_pct = _max_conf_pct()
    contrib = 0.0
    detail: dict[str, Any] = {"enabled": True, "components": {}}

    sector = _pair_sector(pair)
    sector_scores = state.get("sector_scores") or {}
    s_score = _f(sector_scores.get(sector))
    if s_score:
        sector_pct = _clamp(s_score / 100.0 * max_pct * 0.5, -max_pct, max_pct)
        contrib += sector_pct
        detail["components"]["sector"] = round(sector_pct, 4)

    macro = state.get("macro_risk") or {}
    level = str(macro.get("risk_level") or "GREEN")
    macro_pen = {"GREEN": 0.0, "YELLOW": -0.02, "ORANGE": -0.06, "RED": -0.10}.get(level, 0.0)
    contrib += macro_pen
    detail["components"]["macro"] = macro_pen
    detail["macro_risk_level"] = level

    inst = state.get("institutional_flow") or {}
    inst_score = _f(inst.get("institutional_flow_score"))
    inst_pct = _clamp(inst_score / 100.0 * max_pct * 0.35, -max_pct * 0.5, max_pct * 0.5)
    contrib += inst_pct
    detail["components"]["institutional"] = round(inst_pct, 4)

    narr = state.get("narrative_momentum") or {}
    narratives = narr.get("narratives") if isinstance(narr.get("narratives"), dict) else narr
    narr_row = narratives.get(sector) if isinstance(narratives, dict) else None
    if isinstance(narr_row, dict):
        strength = str(narr_row.get("strength") or "NEUTRAL")
        narr_map = {
            "VERY_STRONG": max_pct * 0.25,
            "STRONG": max_pct * 0.15,
            "NEUTRAL": 0.0,
            "WEAK": -max_pct * 0.1,
            "VERY_WEAK": -max_pct * 0.15,
        }
        narr_pct = narr_map.get(strength, 0.0)
        contrib += narr_pct
        detail["components"]["narrative"] = round(narr_pct, 4)

    contrib = _clamp(contrib, -max_pct, max_pct)
    adjusted = base_score * (1.0 + contrib)
    detail["adjustment_pct"] = round(contrib, 4)
    detail["base_score"] = round(base_score, 4)
    detail["adjusted_score"] = round(adjusted, 4)
    detail["pair_sector"] = sector
    detail["advisory_only"] = True
    return adjusted, detail


def macro_confidence_penalty(engine: Any = None) -> float:
    """RED macro → reduce confidence only (negative pct, never force sell)."""
    state: dict[str, Any] = {}
    if engine is not None:
        state = dict(getattr(engine, "_news_intelligence", {}) or {})
    if not state:
        try:
            from core.news_intelligence.news_cache import load_state

            state = load_state()
        except Exception:
            return 0.0
    macro = state.get("macro_risk") or {}
    level = str(macro.get("risk_level") or "GREEN")
    return {"RED": -0.08, "ORANGE": -0.04, "YELLOW": -0.02}.get(level, 0.0)
