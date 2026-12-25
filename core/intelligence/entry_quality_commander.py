"""
Entry Quality Commander — per-candidate quality scoring for ranking.

Promotes high-quality opportunities and demotes mediocre ones without blocking
entries solely for imperfect macro conditions.

final_rank_score = consensus_score × quality_multiplier
"""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any

import config

log = logging.getLogger(__name__)

_REPO = Path(__file__).resolve().parents[2]
_STATE_PATH = _REPO / "data" / "ops" / "entry_quality_commander_state.json"

_QUALITY_MULT: dict[str, float] = {
    "POOR": 0.50,
    "AVERAGE": 0.80,
    "GOOD": 1.10,
    "ELITE": 1.30,
}

_BTC_ALIGNMENT: dict[str, float] = {
    "strong_bullish": 95.0,
    "bullish": 82.0,
    "neutral": 55.0,
    "bearish": 32.0,
    "strong_bearish": 18.0,
}


def _enabled() -> bool:
    return bool(getattr(config, "ENTRY_QUALITY_COMMANDER_ENABLED", True))


def entry_quality_ranking_active() -> bool:
    return _enabled()


def _f(x: Any, d: float = 0.0) -> float:
    try:
        v = float(x)
        return v if v == v else d
    except (TypeError, ValueError):
        return d


def _clamp(v: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, v))


def classify_entry_quality(score: float) -> str:
    s = _clamp(_f(score, 50.0))
    if s <= 40:
        return "POOR"
    if s <= 60:
        return "AVERAGE"
    if s <= 80:
        return "GOOD"
    return "ELITE"


def quality_multiplier_for_class(qclass: str) -> float:
    custom = getattr(config, "ENTRY_QUALITY_MULT", None)
    if isinstance(custom, dict) and qclass in custom:
        return max(0.1, _f(custom.get(qclass), 1.0))
    return _QUALITY_MULT.get(str(qclass or "AVERAGE").upper(), 0.80)


def _component_weights() -> dict[str, float]:
    return {
        "sector_health": 0.25,
        "market_breadth": 0.20,
        "btc_alignment": 0.15,
        "volume_quality": 0.15,
        "structure_quality": 0.10,
        "orderbook_quality": 0.05,
        "recent_pair_performance": 0.05,
        "predictive_confidence": 0.05,
    }


def _sector_health_component(pair: str, engine: Any | None) -> float:
    try:
        from core.intelligence.sector_commander import sector_context_for_pair

        ctx = sector_context_for_pair(pair, engine)
        return _clamp(_f(ctx.get("sector_health_score"), 50.0))
    except Exception:
        return 50.0


def _market_breadth_component(engine: Any | None) -> float:
    sentiment = getattr(engine, "_market_sentiment", None) if engine else None
    if isinstance(sentiment, dict) and sentiment.get("breadth_ratio") is not None:
        return _clamp(_f(sentiment.get("breadth_ratio")) * 100.0)
    return 50.0


def _btc_alignment_component(btc_bias: str, trace: dict[str, Any]) -> float:
    bias = str(btc_bias or trace.get("_btc_bias") or "neutral").strip().lower()
    base = 55.0
    for key, val in _BTC_ALIGNMENT.items():
        if key in bias:
            base = val
            break
    direction = str(trace.get("direction_bias") or "").lower()
    if direction == "bullish" and "bearish" not in bias:
        base = min(100.0, base + 5.0)
    elif direction == "bearish" and "bullish" not in bias:
        base = max(0.0, base - 5.0)
    return _clamp(base)


def _volume_quality_component(
    trace: dict[str, Any],
    post_pred: dict[str, Any],
    pre_pred: dict[str, Any],
) -> float:
    for src in (post_pred, pre_pred, trace):
        if not isinstance(src, dict):
            continue
        vq = _f(src.get("volume_quality"), -1.0)
        if vq >= 0:
            return _clamp(vq * 100.0 if vq <= 1.0 else vq)
        rv = _f(src.get("rv_score"), -1.0)
        if rv >= 0:
            return _clamp(rv * 100.0 if rv <= 1.0 else rv)
        liq = _f(src.get("liquidity_score"), -1.0)
        if liq >= 0:
            return _clamp(liq * 100.0 if liq <= 1.0 else liq)
        if src.get("liquidity_pass") is True:
            return 72.0
    return 50.0


def _structure_quality_component(trace: dict[str, Any]) -> float:
    st = _f(trace.get("structure_score"), -1.0)
    if st >= 0:
        return _clamp(st * 100.0 if st <= 1.0 else st)
    snap = trace.get("structure_snapshot") or {}
    if isinstance(snap, dict):
        cex = snap.get("cex") or {}
        if isinstance(cex, dict):
            pen = _f(cex.get("penalty"), 0.0)
            if pen > 0:
                return _clamp(100.0 - pen * 100.0)
    state = str(trace.get("structure_state") or trace.get("momentum_state") or "").upper()
    if state in ("ACCEL", "CONTINUATION", "STRONG"):
        return 78.0
    if state in ("EXHAUSTED", "BLOCKED", "FADE"):
        return 35.0
    return 50.0


def _orderbook_quality_component(ob_met: Any, post_pred: dict[str, Any]) -> float:
    score = 50.0
    if ob_met is not None and bool(getattr(ob_met, "valid", False)):
        spread = _f(getattr(ob_met, "spread_pct", None), 0.5)
        if spread <= 0.05:
            score += 25.0
        elif spread <= 0.12:
            score += 15.0
        elif spread <= 0.25:
            score += 5.0
        else:
            score -= 10.0
        imb = _f(getattr(ob_met, "imbalance_ratio", None), 1.0)
        if imb >= 1.05:
            score += 12.0
        elif imb >= 0.95:
            score += 5.0
        elif imb < 0.80:
            score -= 12.0
    eq = _f(post_pred.get("execution_quality_prediction"), -1.0)
    if eq >= 0:
        score = 0.65 * score + 0.35 * _clamp(eq * 100.0 if eq <= 1.0 else eq)
    return _clamp(score)


def _recent_pair_performance_component(pair: str) -> float:
    try:
        from core.intelligence.consensus_adaptive_gate import pair_adaptive_tier, pair_trade_stats

        stats = pair_trade_stats()
        tier = pair_adaptive_tier(pair, stats)
        row = stats.get(str(pair or "").strip()) or {}
        n = int(row.get("n") or 0)
        if n <= 0 or tier == "explore":
            return 52.0
        wr = _f(row.get("wr"), 0.5)
        pnl = _f(row.get("pnl"))
        base = _clamp(wr * 100.0)
        if pnl > 0:
            base = min(100.0, base + 5.0)
        elif pnl < 0:
            base = max(0.0, base - 5.0)
        if tier == "good":
            base = min(100.0, base + 8.0)
        elif tier == "weak":
            base = max(0.0, base - 10.0)
        return _clamp(base)
    except Exception:
        return 50.0


def _predictive_confidence_component(
    trace: dict[str, Any],
    post_pred: dict[str, Any],
    pre_pred: dict[str, Any],
) -> float:
    for src in (post_pred, pre_pred, trace):
        if not isinstance(src, dict):
            continue
        for key in (
            "predictive_confidence",
            "combined_entry_confidence",
            "calibrated_confidence",
        ):
            val = _f(src.get(key), -1.0)
            if val >= 0:
                return _clamp(val * 100.0 if val <= 1.0 else val)
    edge = _f(trace.get("final_edge_score"), -1.0)
    if edge >= 0:
        return _clamp(edge * 100.0 if edge <= 1.0 else edge)
    return 50.0


def compute_entry_quality(
    candidate: dict[str, Any],
    *,
    engine: Any | None = None,
) -> dict[str, Any]:
    """Compute entry quality score, class, multiplier, and final_rank_score."""
    pair = str(candidate.get("pair") or "")
    trace = dict(candidate.get("decision_trace") or {})
    post_pred = dict(candidate.get("post_pred") or {})
    pre_pred = dict(candidate.get("pre_pred") or {})
    btc_bias = str(candidate.get("btc_bias") or trace.get("_btc_bias") or "neutral")
    consensus = max(0.0, _f(candidate.get("consensus_score")))

    components = {
        "sector_health": round(_sector_health_component(pair, engine), 2),
        "market_breadth": round(_market_breadth_component(engine), 2),
        "btc_alignment": round(_btc_alignment_component(btc_bias, trace), 2),
        "volume_quality": round(_volume_quality_component(trace, post_pred, pre_pred), 2),
        "structure_quality": round(_structure_quality_component(trace), 2),
        "orderbook_quality": round(
            _orderbook_quality_component(candidate.get("ob_met"), post_pred), 2
        ),
        "recent_pair_performance": round(_recent_pair_performance_component(pair), 2),
        "predictive_confidence": round(
            _predictive_confidence_component(trace, post_pred, pre_pred), 2
        ),
    }
    weights = _component_weights()
    raw = sum(_f(components[k]) * weights[k] for k in weights)
    score = round(_clamp(raw), 1)
    qclass = classify_entry_quality(score)
    mult = quality_multiplier_for_class(qclass)
    final_rank = round(consensus * mult, 3)

    return {
        "entry_quality_score": score,
        "entry_quality_class": qclass,
        "quality_multiplier": mult,
        "final_rank_score": final_rank,
        "entry_quality_components": components,
        "consensus_score_base": consensus,
    }


def apply_entry_quality_ranking(
    candidates: list[dict[str, Any]],
    *,
    engine: Any | None = None,
    persist: bool = True,
) -> list[dict[str, Any]]:
    """
    Attach quality fields and final_rank_score to each candidate.
    Does not filter — ranking only.
    """
    if not candidates:
        return candidates
    if not _enabled():
        out = []
        for c in candidates:
            row = dict(c)
            cs = _f(row.get("consensus_score"))
            row["final_rank_score"] = _f(row.get("adaptive_rank_score"), cs) or cs
            row["entry_quality_enabled"] = False
            out.append(row)
        return out

    out: list[dict[str, Any]] = []
    for c in candidates:
        row = dict(c)
        q = compute_entry_quality(row, engine=engine)
        row.update(q)
        row["entry_quality_enabled"] = True
        trace = row.get("decision_trace")
        if isinstance(trace, dict):
            trace = dict(trace)
            trace["entry_quality"] = {
                "score": q["entry_quality_score"],
                "class": q["entry_quality_class"],
                "multiplier": q["quality_multiplier"],
                "final_rank_score": q["final_rank_score"],
                "components": q["entry_quality_components"],
            }
            row["decision_trace"] = trace
        out.append(row)

    if persist and out:
        _save_ranking_snapshot(out)

    return out


def ranking_sort_key(candidate: dict[str, Any], *, floor: float | None = None) -> tuple:
    """Primary ranking key — final_rank_score with optional consensus floor penalty."""
    frs = _f(candidate.get("final_rank_score"))
    if frs <= 0:
        frs = _f(candidate.get("adaptive_rank_score", candidate.get("consensus_score")))
    if floor is not None and _f(candidate.get("consensus_score")) < floor:
        frs -= 1000.0
    return (
        frs,
        _f(candidate.get("final_edge_score")),
        _f(candidate.get("final_live_score")),
        _f(candidate.get("execution_confidence")),
    )


def _save_ranking_snapshot(candidates: list[dict[str, Any]]) -> None:
    preview = []
    for c in sorted(
        candidates,
        key=lambda x: _f(x.get("final_rank_score")),
        reverse=True,
    )[:20]:
        preview.append(
            {
                "pair": c.get("pair"),
                "consensus_score": _f(c.get("consensus_score")),
                "entry_quality_score": _f(c.get("entry_quality_score")),
                "entry_quality_class": c.get("entry_quality_class"),
                "quality_multiplier": _f(c.get("quality_multiplier"), 1.0),
                "final_rank_score": _f(c.get("final_rank_score")),
            }
        )
    payload = {
        "enabled": True,
        "timestamp": time.time(),
        "candidate_count": len(candidates),
        "preview": preview,
        "quality_bands": [
            {"class": "POOR", "range": "0–40", "multiplier": 0.50},
            {"class": "AVERAGE", "range": "41–60", "multiplier": 0.80},
            {"class": "GOOD", "range": "61–80", "multiplier": 1.10},
            {"class": "ELITE", "range": "81–100", "multiplier": 1.30},
        ],
        "weights": _component_weights(),
    }
    try:
        _STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = _STATE_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        os.replace(tmp, _STATE_PATH)
    except Exception:
        log.debug("[ENTRY_QUALITY] state save failed", exc_info=True)


def load_state() -> dict[str, Any]:
    if not _STATE_PATH.is_file():
        return {"enabled": _enabled(), "preview": [], "timestamp": 0.0}
    try:
        raw = json.loads(_STATE_PATH.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return raw
    except Exception:
        pass
    return {"enabled": _enabled(), "preview": [], "timestamp": 0.0}


def build_dashboard_payload() -> dict[str, Any]:
    state = load_state()
    return {
        "enabled": bool(state.get("enabled", _enabled())),
        "ts": _f(state.get("timestamp"), time.time()),
        "candidate_count": int(state.get("candidate_count") or 0),
        "preview": state.get("preview") or [],
        "quality_bands": state.get("quality_bands") or [],
        "weights": state.get("weights") or _component_weights(),
        "multipliers": dict(_QUALITY_MULT),
    }


def log_entry_quality_ranking(
    ranked: list[dict[str, Any]],
    *,
    selected: list[dict[str, Any]] | None = None,
) -> None:
    if not _enabled() or not ranked:
        return
    selected = selected or []
    lines = ["ENTRY_QUALITY_RANK | pair consensus quality× mult final_rank edge"]
    for i, c in enumerate(ranked[:15], start=1):
        mark = "→" if c in selected else " "
        lines.append(
            f"  {mark} #{i:2d} {str(c.get('pair') or '?'):14s} "
            f"{_f(c.get('consensus_score')):5.1f} "
            f"{_f(c.get('entry_quality_score')):5.1f} "
            f"{str(c.get('entry_quality_class') or '?'):7s} "
            f"{_f(c.get('quality_multiplier')):4.2f} "
            f"{_f(c.get('final_rank_score')):6.1f} "
            f"{_f(c.get('final_edge_score')):5.3f}"
        )
    log.info("\n".join(lines))
