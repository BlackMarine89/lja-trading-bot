"""Event-candidate AI gate — BUY / WAIT / IGNORE before deep pipeline."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

import config

from core.events.event_object import MarketEvent
from core.events.fast_filter import EventCandidate
from core.events.lifecycle import log_confirmed
from core.events.pattern_memory import pattern_boost

log = logging.getLogger(__name__)


@dataclass
class EventAIDecision:
    pair: str
    action: str  # BUY | WAIT | IGNORE
    reasoning: str
    confidence: float = 0.0
    primary_event_type: str = ""
    composite_score: float = 0.0
    strategy_hint: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "pair": self.pair,
            "action": self.action,
            "reasoning": self.reasoning,
            "confidence": round(self.confidence, 3),
            "primary_event_type": self.primary_event_type,
            "composite_score": round(self.composite_score, 4),
            "strategy_hint": self.strategy_hint,
            "metadata": dict(self.metadata or {}),
        }


def _btc_penalty(btc_bias: str) -> float:
    b = str(btc_bias or "neutral").lower()
    if b in ("bearish", "bear"):
        return -0.12
    if b in ("bullish", "bull"):
        return 0.05
    return 0.0


def _score_candidate(c: EventCandidate, *, btc_bias: str) -> tuple[float, list[str]]:
    reasons: list[str] = []
    base = float(c.composite_score or 0)
    top = (c.events or [None])[0]
    ev: MarketEvent | None = top if isinstance(top, MarketEvent) else None
    if ev is None and c.events:
        try:
            row = c.events[0]
            if isinstance(row, dict):
                ev = MarketEvent.from_dict(row)
        except Exception:
            ev = None

    strength = float(getattr(ev, "strength", 0) or 0)
    edge = float(getattr(ev, "expected_edge", 0) or 0)
    conf = float(getattr(ev, "confidence", 0) or 0)
    score = base * 0.45 + strength * 0.25 + edge * 0.20 + conf * 0.10

    if ev:
        score += pattern_boost(ev.event_type, session=ev.session, regime=ev.market_regime)
        reasons.append(f"event={ev.event_type}")

    score += _btc_penalty(btc_bias)
    if btc_bias.lower() in ("bearish", "bear"):
        reasons.append("btc_bearish_penalty")

    min_buy = float(getattr(config, "EVENT_AI_BUY_MIN_SCORE", 0.62) or 0.62)
    min_wait = float(getattr(config, "EVENT_AI_WAIT_MIN_SCORE", 0.48) or 0.48)

    return score, reasons


def evaluate_event_candidate(
    candidate: EventCandidate,
    *,
    btc_bias: str = "neutral",
) -> EventAIDecision:
    score, reasons = _score_candidate(candidate, btc_bias=btc_bias)
    min_buy = float(getattr(config, "EVENT_AI_BUY_MIN_SCORE", 0.62) or 0.62)
    min_wait = float(getattr(config, "EVENT_AI_WAIT_MIN_SCORE", 0.48) or 0.48)

    top = (candidate.events or [None])[0]
    ev_type = candidate.primary_event_type or getattr(top, "event_type", "") or ""

    if score >= min_buy:
        action = "BUY"
        reasoning = f"score={score:.3f}>={min_buy:.2f} " + "; ".join(reasons)
        confidence = min(0.95, score)
    elif score >= min_wait:
        action = "WAIT"
        reasoning = f"score={score:.3f} wait band [{min_wait:.2f},{min_buy:.2f})"
        confidence = score * 0.85
    else:
        action = "IGNORE"
        reasoning = f"score={score:.3f}<{min_wait:.2f}"
        confidence = score * 0.5

    decision = EventAIDecision(
        pair=str(candidate.pair or ""),
        action=action,
        reasoning=reasoning,
        confidence=confidence,
        primary_event_type=str(ev_type),
        composite_score=float(candidate.composite_score or 0),
        strategy_hint=str(candidate.strategy_hint or ""),
        metadata={"ai_score": round(score, 4), "btc_bias": btc_bias},
    )

    if action == "BUY" and top and hasattr(top, "event_type"):
        try:
            log_confirmed(top)
        except Exception:
            pass

    return decision


def evaluate_event_candidates(
    candidates: list[EventCandidate],
    *,
    btc_bias: str = "neutral",
) -> list[EventAIDecision]:
    out = [evaluate_event_candidate(c, btc_bias=btc_bias) for c in (candidates or [])]
    buys = sum(1 for d in out if d.action == "BUY")
    if out and bool(getattr(config, "EVENT_ENGINE_LOG", False)):
        log.info(
            "[EVENT_AI] candidates=%s buy=%s wait=%s ignore=%s",
            len(out),
            buys,
            sum(1 for d in out if d.action == "WAIT"),
            sum(1 for d in out if d.action == "IGNORE"),
        )
    return out
