"""
Root-cause classifier for hard-stop closes (Parts 2–3).
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any

import config

from core.forensics.hard_stop_causes import (
    ALL_CAUSES,
    BREADTH_FAILURE,
    BTC_WEAKNESS,
    CAUSE_WEIGHTS,
    CHASED_MOVE,
    LOW_CONSENSUS_ENTRY,
    REENTRY_AFTER_LOSS,
    SECTOR_WEAKNESS,
    VOLATILITY_EXPANSION,
    VOLUME_TRAP,
    empty_cause_scores,
    forensic_causes_list,
    pick_primary_cause,
)
from core.risk.hard_stop_pair_gate import is_hard_stop_reason

log = logging.getLogger(__name__)

_REPO = Path(__file__).resolve().parents[2]
_TRADES_JSONL = _REPO / "data" / "trades.jsonl"
_TRACE_DIR = _REPO / "data" / "decision_traces"


def _f(x: Any, d: float = 0.0) -> float:
    try:
        v = float(x)
        return v if v == v else d
    except (TypeError, ValueError):
        return d


def is_hard_stop_forensic_reason(reason: str) -> bool:
    """Match HARD_STOP, HARD_STOP_LOSS, STOP_LOSS, EMERGENCY_STOP (not trail/floor)."""
    if is_hard_stop_reason(reason):
        return True
    r = str(reason or "").strip().upper().replace(" ", "_")
    if r in ("STOP_LOSS", "EMERGENCY_STOP"):
        return True
    if "EMERGENCY" in r and "STOP" in r:
        return True
    if "STOP" in r and "LOSS" in r:
        if "TRAIL" in r or "PROFIT" in r or "FLOOR" in r or "BREAKEVEN" in r:
            return False
        return True
    return False


def _load_entry_trace(pair: str, opened_at: float) -> dict[str, Any]:
    safe = str(pair or "").replace("/", "_")
    path = _TRACE_DIR / f"{safe}.json"
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return {}
        ts = _f(raw.get("ts"))
        if opened_at > 0 and ts > 0 and abs(ts - opened_at) > 7200:
            return raw
        return raw
    except Exception:
        return {}


def _feature(pos: Any, rec: dict[str, Any], trace: dict[str, Any]) -> dict[str, Any]:
    fp = getattr(pos, "feature_payload", None) or rec.get("feature_payload") or {}
    if not isinstance(fp, dict):
        fp = {}
    merged = dict(fp)
    for k in ("consensus_score", "consensus_breakdown", "market_score", "sector_score"):
        if k in trace and k not in merged:
            merged[k] = trace[k]
    return merged


def _btc_weakness(
    pos: Any,
    rec: dict[str, Any],
    trace: dict[str, Any],
    *,
    opened_at: float,
    closed_at: float,
) -> tuple[float, dict[str, Any]]:
    evidence: dict[str, Any] = {}
    score = 0.0
    bias = str(getattr(pos, "btc_bias", "") or rec.get("btc_bias") or trace.get("_btc_bias") or "").lower()
    evidence["btc_bias_at_entry"] = bias

    if bias in ("bearish", "bear"):
        score += 0.55
        evidence["bearish_at_entry"] = True

    drops: dict[str, float] = {}
    try:
        from core.analysis.market_scanner import fetch_ohlcv

        for tf, weight in (("15m", 0.35), ("1h", 0.35), ("4h", 0.30)):
            df = fetch_ohlcv("BTC/USDT", timeframe=tf, limit=48)
            if df is None or len(df) < 5:
                continue
            entry_idx = max(0, len(df) - 12)
            entry_px = _f(df["close"].iloc[entry_idx])
            exit_px = _f(df["close"].iloc[-1])
            if entry_px > 0:
                chg = (exit_px / entry_px - 1.0) * 100.0
                drops[tf] = round(chg, 3)
                if chg <= -0.8:
                    score += weight
    except Exception:
        log.debug("[HS_FORENSIC] BTC OHLCV skipped", exc_info=True)

    evidence["btc_change_pct"] = drops
    if any(v <= -1.5 for v in drops.values()):
        score = min(1.0, score + 0.25)
        evidence["significant_btc_drop"] = True

    if score <= 0:
        return 0.0, evidence
    return round(CAUSE_WEIGHTS[BTC_WEAKNESS] * min(1.0, score), 2), evidence


def _sector_weakness(pos: Any, rec: dict[str, Any], trace: dict[str, Any], feat: dict[str, Any]) -> tuple[float, dict]:
    evidence: dict[str, Any] = {}
    pair = str(getattr(pos, "pair", "") or rec.get("pair") or "")
    sector = ""
    try:
        from core.dynamic_sector_classifier import resolve_sector

        sector = resolve_sector(pair)
    except Exception:
        sector = str(feat.get("sector") or trace.get("sector") or "OTHER")
    evidence["sector"] = sector

    sector_score = _f(feat.get("sector_score") or trace.get("sector_score"))
    if sector_score > 0:
        evidence["sector_score_at_entry"] = sector_score
    structure = str(trace.get("structure_state") or trace.get("expansion_state") or "").upper()
    if structure in ("OVEREXTENDED", "EXHAUSTED", "WEAK"):
        evidence["structure_state"] = structure
        return round(CAUSE_WEIGHTS[SECTOR_WEAKNESS] * 0.7, 2), evidence
    if sector_score > 0 and sector_score < 40:
        return round(CAUSE_WEIGHTS[SECTOR_WEAKNESS] * 0.85, 2), evidence
    regime = str(getattr(pos, "regime", "") or rec.get("regime") or "").upper()
    if regime == "TRENDING_VOLATILE":
        evidence["volatile_regime"] = True
        return round(CAUSE_WEIGHTS[SECTOR_WEAKNESS] * 0.45, 2), evidence
    return 0.0, evidence


def _breadth_failure(trace: dict[str, Any], feat: dict[str, Any]) -> tuple[float, dict]:
    evidence: dict[str, Any] = {}
    breadth = _f(
        feat.get("breadth_ratio")
        or trace.get("breadth_ratio")
        or (trace.get("market_sentiment") or {}).get("breadth_ratio")
    )
    if breadth <= 0:
        specs = (trace.get("consensus_breakdown") or {}).get("specialists") or {}
        mce = specs.get("mce") or {}
        breadth = _f(mce.get("breadth"))
    if breadth <= 0:
        return 0.0, evidence
    evidence["breadth_ratio"] = round(breadth, 4)
    if breadth < 0.35:
        return CAUSE_WEIGHTS[BREADTH_FAILURE], evidence
    if breadth < 0.45:
        return round(CAUSE_WEIGHTS[BREADTH_FAILURE] * 0.6, 2), evidence
    return 0.0, evidence


def _chased_move(pos: Any, trace: dict[str, Any], feat: dict[str, Any]) -> tuple[float, dict]:
    evidence: dict[str, Any] = {}
    score_frac = 0.0
    snap = trace.get("structure_snapshot") or {}
    cex = snap.get("cex") or {}
    ema_dist = _f(cex.get("ema_dist_atr") or feat.get("ema_dist_atr"))
    if ema_dist > 0:
        evidence["ema_dist_atr"] = round(ema_dist, 3)
        if ema_dist >= 2.0:
            score_frac = max(score_frac, 1.0)
        elif ema_dist >= 1.5:
            score_frac = max(score_frac, 0.75)
        elif ema_dist >= 1.2:
            score_frac = max(score_frac, 0.5)

    vwap_dist = _f(feat.get("vwap_dist_atr") or trace.get("vwap_dist_atr"))
    if vwap_dist > 0:
        evidence["vwap_dist_atr"] = round(vwap_dist, 3)
        if vwap_dist >= 2.0:
            score_frac = max(score_frac, 1.0)
        elif vwap_dist >= 1.5:
            score_frac = max(score_frac, 0.7)

    if getattr(pos, "continuation_exhausted", False) or trace.get("structure_state") == "OVEREXTENDED":
        evidence["continuation_exhausted"] = True
        score_frac = max(score_frac, 0.85)

    penalties = trace.get("structure_penalties") or {}
    if _f(penalties.get("overextended")) > 0:
        evidence["overextended_penalty"] = penalties.get("overextended")
        score_frac = max(score_frac, 0.8)

    if score_frac <= 0:
        return 0.0, evidence
    return round(CAUSE_WEIGHTS[CHASED_MOVE] * min(1.0, score_frac), 2), evidence


def _volume_trap(pos: Any, rec: dict[str, Any], trace: dict[str, Any]) -> tuple[float, dict]:
    evidence: dict[str, Any] = {}
    vol_ratio = _f(getattr(pos, "vol_ratio", 0) or rec.get("vol_ratio"))
    mce = (trace.get("structure_snapshot") or {}).get("mce") or {}
    rv = _f(mce.get("rv_score") or trace.get("rv_score"))
    evidence["vol_ratio"] = round(vol_ratio, 3)
    if rv > 0:
        evidence["rv_score"] = round(rv, 3)

    peak = _f(rec.get("max_profit_pct") or rec.get("mfe_pct") or getattr(pos, "peak_profit_pct", 0))
    if peak > 5:
        peak = peak / 100.0
    evidence["peak_profit_pct"] = round(peak * 100, 3)

    spike = vol_ratio >= 1.8 or rv >= 0.75
    weak_follow = peak < 0.003 and _f(rec.get("hold_minutes")) < 90
    if spike and weak_follow:
        return CAUSE_WEIGHTS[VOLUME_TRAP], evidence
    if spike and peak < 0.008:
        return round(CAUSE_WEIGHTS[VOLUME_TRAP] * 0.65, 2), evidence
    return 0.0, evidence


def _reentry_after_loss(pair: str, opened_at: float) -> tuple[float, dict]:
    evidence: dict[str, Any] = {"pair": pair}
    score_frac = 0.0
    try:
        from core.risk.hard_stop_pair_gate import hard_stop_count_in_window

        hs_count = hard_stop_count_in_window(pair, now=opened_at + 1)
        if hs_count >= 1:
            evidence["prior_hard_stops_in_window"] = hs_count
            score_frac = max(score_frac, 0.7 if hs_count == 1 else 1.0)
    except Exception:
        pass

    try:
        cooldown_path = _REPO / "data" / "ops" / "live_reentry_cooldown.json"
        if cooldown_path.is_file() and opened_at > 0:
            raw = json.loads(cooldown_path.read_text(encoding="utf-8"))
            meta = (raw.get("pairs") or {}).get(pair) or {}
            until = _f(meta.get("until") if isinstance(meta, dict) else 0)
            if until > opened_at:
                evidence["reentry_cooldown_active"] = meta.get("reason") or "cooldown"
                score_frac = max(score_frac, 0.55)
    except Exception:
        pass

    recent_losses = 0
    if _TRADES_JSONL.is_file():
        try:
            cutoff = opened_at - 86400 * 3 if opened_at > 0 else time.time() - 86400 * 3
            for line in _TRADES_JSONL.read_text(encoding="utf-8").splitlines()[-400:]:
                if not line.strip():
                    continue
                row = json.loads(line)
                if str(row.get("pair") or "") != pair:
                    continue
                closed = _f(row.get("closed_at") or row.get("ts"))
                if closed > 0 and closed < cutoff:
                    continue
                if closed > opened_at:
                    continue
                pnl = _f(row.get("pnl_quote") or row.get("realized_pnl_quote"))
                if pnl < 0:
                    recent_losses += 1
                    if is_hard_stop_forensic_reason(str(row.get("exit_reason") or "")):
                        evidence["recent_hard_stop"] = True
                        score_frac = max(score_frac, 1.0)
        except Exception:
            pass
    evidence["recent_losses_3d"] = recent_losses
    if recent_losses >= 2:
        score_frac = max(score_frac, 0.85)

    if score_frac <= 0:
        return 0.0, evidence
    return round(CAUSE_WEIGHTS[REENTRY_AFTER_LOSS] * min(1.0, score_frac), 2), evidence


def _low_consensus_entry(pos: Any, rec: dict[str, Any], trace: dict[str, Any], feat: dict[str, Any]) -> tuple[float, dict]:
    evidence: dict[str, Any] = {}
    signal_score = _f(getattr(pos, "signal_score", 0) or rec.get("signal_score"))
    final_score = _f(getattr(pos, "final_score", 0) or rec.get("final_score"))
    cont_q = _f(getattr(pos, "continuation_quality", 0) or rec.get("continuation_quality"))
    consensus = _f(feat.get("consensus_score") or trace.get("consensus_score"))
    evidence.update(
        {
            "signal_score": signal_score,
            "final_score": final_score,
            "continuation_quality": cont_q,
            "consensus_score": consensus,
        }
    )

    bd = trace.get("consensus_breakdown") or feat.get("consensus_breakdown") or {}
    specs = bd.get("specialists") if isinstance(bd, dict) else {}
    if isinstance(specs, dict):
        evidence["specialist_scores"] = {
            k: round(_f((v or {}).get("score") if isinstance(v, dict) else v), 3)
            for k, v in specs.items()
            if k in ("regime", "mce", "predictive", "memory", "liquidity", "btc")
        }

    weak_points = 0
    min_consensus = float(getattr(config, "CONSENSUS_MIN_SCORE", 55) or 55)
    if consensus > 0 and consensus < min_consensus + 3:
        weak_points += 1
    if signal_score > 0 and signal_score < min_consensus:
        weak_points += 1
    if cont_q > 0 and cont_q < 0.45:
        weak_points += 1
    edge = _f(trace.get("final_edge_score") or trace.get("edge_confidence"))
    if edge > 0 and edge < _f(trace.get("required_edge"), 0.58):
        weak_points += 1
        evidence["edge_below_required"] = True

    if weak_points >= 2:
        return round(CAUSE_WEIGHTS[LOW_CONSENSUS_ENTRY] * min(1.0, weak_points / 3.0), 2), evidence
    if weak_points == 1:
        return round(CAUSE_WEIGHTS[LOW_CONSENSUS_ENTRY] * 0.45, 2), evidence
    return 0.0, evidence


def _volatility_expansion(pos: Any, rec: dict[str, Any], trace: dict[str, Any]) -> tuple[float, dict]:
    evidence: dict[str, Any] = {}
    regime = str(getattr(pos, "regime", "") or rec.get("regime") or "").upper()
    atr_pct = _f(rec.get("atr_pct") or getattr(pos, "atr", 0))
    if atr_pct > 0.5:
        atr_pct = atr_pct / 100.0
    evidence["atr_pct"] = round(atr_pct * 100, 3)
    evidence["regime"] = regime

    score_frac = 0.0
    if regime in ("TRENDING_VOLATILE", "HIGH_VOLATILITY", "HIGH_VOL"):
        score_frac = 0.55
    penalties = trace.get("structure_penalties") or {}
    if _f(penalties.get("expansion")) >= 0.12:
        evidence["expansion_penalty"] = penalties.get("expansion")
        score_frac = max(score_frac, 0.8)
    if atr_pct >= 0.04:
        score_frac = max(score_frac, 0.7)
    elif atr_pct >= 0.025:
        score_frac = max(score_frac, 0.45)

    mce = (trace.get("structure_snapshot") or {}).get("mce") or {}
    if str(mce.get("momentum_state") or "").upper() in ("OVEREXTENDED", "EUPHORIA"):
        evidence["momentum_state"] = mce.get("momentum_state")
        score_frac = max(score_frac, 0.75)

    if score_frac <= 0:
        return 0.0, evidence
    return round(CAUSE_WEIGHTS[VOLATILITY_EXPANSION] * min(1.0, score_frac), 2), evidence


def classify_hard_stop(pos: Any, rec: dict[str, Any]) -> dict[str, Any]:
    """Evaluate all categories; return forensic classification payload."""
    opened_at = _f(getattr(pos, "opened_at", 0) or rec.get("opened_at"))
    closed_at = _f(getattr(pos, "closed_at", 0) or rec.get("closed_at") or time.time())
    pair = str(getattr(pos, "pair", "") or rec.get("pair") or "")
    trace = _load_entry_trace(pair, opened_at)
    feat = _feature(pos, rec, trace)

    scores = empty_cause_scores()
    evidence_all: dict[str, Any] = {}

    checks = [
        (BTC_WEAKNESS, lambda: _btc_weakness(pos, rec, trace, opened_at=opened_at, closed_at=closed_at)),
        (SECTOR_WEAKNESS, lambda: _sector_weakness(pos, rec, trace, feat)),
        (BREADTH_FAILURE, lambda: _breadth_failure(trace, feat)),
        (CHASED_MOVE, lambda: _chased_move(pos, trace, feat)),
        (VOLUME_TRAP, lambda: _volume_trap(pos, rec, trace)),
        (REENTRY_AFTER_LOSS, lambda: _reentry_after_loss(pair, opened_at)),
        (LOW_CONSENSUS_ENTRY, lambda: _low_consensus_entry(pos, rec, trace, feat)),
        (VOLATILITY_EXPANSION, lambda: _volatility_expansion(pos, rec, trace)),
    ]

    for cause, fn in checks:
        try:
            pts, ev = fn()
            if pts > 0:
                scores[cause] = pts
                evidence_all[cause] = ev
        except Exception:
            log.debug("[HS_FORENSIC] cause=%s classify failed", cause, exc_info=True)

    primary, confidence = pick_primary_cause(scores)
    return {
        "forensic_causes": forensic_causes_list(scores),
        "cause_scores": scores,
        "primary_cause": primary,
        "confidence": confidence,
        "cause_evidence": evidence_all,
    }
