"""
Pair loss attention watchlist — heavy losers get extra scrutiny.

Not a hard blacklist: new entries are skipped unless tape + score clearly
justify the trade (bullish BTC, calm regime, strong edge score).
Exits and recovery are unaffected.
"""

from __future__ import annotations

import json
import logging
from functools import lru_cache
from pathlib import Path
from typing import Any

import config

log = logging.getLogger(__name__)

_REPO = Path(__file__).resolve().parents[2]
_REGISTRY_PATH = _REPO / "data" / "ops" / "pair_loss_attention_registry.json"


def _enabled() -> bool:
    return bool(getattr(config, "PAIR_LOSS_ATTENTION_ENABLED", True))


def _pair_base(pair: str) -> str:
    return str(pair or "").split("/")[0].strip().upper()


def _normalize_pair(pair: str) -> str:
    try:
        return config.normalize_pair(pair)
    except Exception:
        return str(pair or "").strip().upper()


@lru_cache(maxsize=1)
def _registry_bases() -> frozenset[str]:
    bases: set[str] = set()
    if _REGISTRY_PATH.is_file():
        try:
            raw = json.loads(_REGISTRY_PATH.read_text(encoding="utf-8"))
            pairs = raw.get("pairs") if isinstance(raw, dict) else {}
            if isinstance(pairs, dict):
                bases.update(str(k).strip().upper() for k in pairs if str(k).strip())
        except Exception:
            log.debug("[PAIR_LOSS_ATTENTION] registry load failed", exc_info=True)
    extra = str(getattr(config, "PAIR_LOSS_ATTENTION_BASES", "") or "").strip()
    for part in extra.replace(";", ",").split(","):
        token = part.strip().upper()
        if token:
            bases.add(token.split("/")[0])
    return frozenset(bases)


def clear_attention_cache() -> None:
    _registry_bases.cache_clear()


def register_hard_stop_attention(pair: str, *, pnl_usdt: float | None = None) -> None:
    """Persist pair on loss-attention list after HARD_STOP (survives restart)."""
    if not _enabled():
        return
    base = _pair_base(pair)
    if not base:
        return
    if base in _registry_bases():
        return
    st: dict[str, Any] = {"version": 1, "updated": "", "pairs": {}}
    if _REGISTRY_PATH.is_file():
        try:
            raw = json.loads(_REGISTRY_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                st = raw
        except Exception:
            pass
    pairs = dict(st.get("pairs") or {})
    if base in pairs:
        clear_attention_cache()
        return
    import datetime as _dt

    pairs[base] = {
        "source": "hard_stop_auto",
        "pnl_usdt": float(pnl_usdt) if pnl_usdt is not None else 0.0,
        "hard_block": True,
    }
    st["pairs"] = pairs
    st["updated"] = _dt.date.today().isoformat()
    _REGISTRY_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = _REGISTRY_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=2), encoding="utf-8")
    import os

    os.replace(tmp, _REGISTRY_PATH)
    clear_attention_cache()
    log.warning("[PAIR_LOSS_ATTENTION] auto-registered base=%s after HARD_STOP", base)


def register_catastrophe_attention(
    pair: str,
    *,
    pnl_usdt: float | None = None,
    signal_source: str = "",
    caller: str = "",
) -> None:
    """Track CATASTROPHE_STOP closes; hard-block after N on same base."""
    if not _enabled():
        return
    base = _pair_base(pair)
    if not base:
        return
    threshold = max(
        1, int(getattr(config, "PAIR_LOSS_ATTENTION_CATASTROPHE_BLOCK_COUNT", 2) or 2)
    )
    st: dict[str, Any] = {"version": 1, "updated": "", "pairs": {}}
    if _REGISTRY_PATH.is_file():
        try:
            raw = json.loads(_REGISTRY_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                st = raw
        except Exception:
            pass
    pairs = dict(st.get("pairs") or {})
    meta = dict(pairs.get(base) or {})
    count = int(meta.get("catastrophe_count") or 0) + 1
    meta["catastrophe_count"] = count
    meta["last_catastrophe_pnl_usdt"] = float(pnl_usdt) if pnl_usdt is not None else 0.0
    if signal_source:
        meta["last_signal_source"] = str(signal_source).strip().upper()
    if caller:
        meta["last_caller"] = str(caller).strip()
    if not meta.get("source"):
        meta["source"] = "catastrophe_auto"
    if count >= threshold:
        meta["hard_block"] = True
    pairs[base] = meta
    import datetime as _dt

    st["pairs"] = pairs
    st["updated"] = _dt.date.today().isoformat()
    _REGISTRY_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = _REGISTRY_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=2), encoding="utf-8")
    import os

    os.replace(tmp, _REGISTRY_PATH)
    clear_attention_cache()
    log.warning(
        "[PAIR_LOSS_ATTENTION] catastrophe base=%s count=%s/%s hard_block=%s signal_source=%s caller=%s",
        base,
        count,
        threshold,
        bool(meta.get("hard_block")),
        meta.get("last_signal_source") or "-",
        meta.get("last_caller") or "-",
    )


def is_pair_loss_attention(pair: str) -> bool:
    if not _enabled():
        return False
    base = _pair_base(pair)
    return bool(base) and base in _registry_bases()


def attention_pair_bases() -> frozenset[str]:
    if not _enabled():
        return frozenset()
    return _registry_bases()


def _min_score() -> float:
    return float(getattr(config, "PAIR_LOSS_ATTENTION_MIN_SCORE", 72.0) or 72.0)


def _min_breadth() -> float:
    return float(getattr(config, "PAIR_LOSS_ATTENTION_MIN_BREADTH", 0.28) or 0.28)


def _blocked_regimes() -> frozenset[str]:
    raw = str(
        getattr(config, "PAIR_LOSS_ATTENTION_BLOCK_REGIMES", "TRENDING_VOLATILE") or ""
    ).strip()
    if not raw:
        return frozenset()
    return frozenset(x.strip().upper() for x in raw.replace(";", ",").split(",") if x.strip())


def _blocked_btc_biases() -> frozenset[str]:
    raw = str(getattr(config, "PAIR_LOSS_ATTENTION_BLOCK_BTC_BIAS", "bearish") or "").strip()
    return frozenset(x.strip().lower() for x in raw.replace(";", ",").split(",") if x.strip())


def _require_bullish_btc() -> bool:
    return bool(getattr(config, "PAIR_LOSS_ATTENTION_REQUIRE_BULLISH_BTC", True))


def _f(v: Any, default: float = 0.0) -> float:
    try:
        return float(v) if v is not None else default
    except (TypeError, ValueError):
        return default


def pair_loss_attention_size_mult(pair: str) -> float:
    if not is_pair_loss_attention(pair):
        return 1.0
    return float(getattr(config, "PAIR_LOSS_ATTENTION_SIZE_MULT", 0.45) or 0.45)


def pair_loss_attention_execution_adjustments(pair: str) -> dict[str, Any]:
    if not is_pair_loss_attention(pair):
        return {"size_mult": 1.0, "log_note": ""}
    mult = pair_loss_attention_size_mult(pair)
    note = (
        f"pair_loss_attention base={_pair_base(pair)} size_mult={mult:.2f} "
        "(exception entry — reduced size)"
    )
    return {"size_mult": mult, "log_note": note}


def evaluate_attention_exception(
    pair: str,
    *,
    score: float | None,
    btc_bias: str,
    regime: str,
    breadth_ratio: float | None = None,
) -> tuple[bool, str]:
    """
    Return (allows_entry, detail) when pair is on the loss-attention list.
    When pair is not on the list, returns (True, "").
    """
    if not is_pair_loss_attention(pair):
        return True, ""

    norm = _normalize_pair(pair)
    bias = str(btc_bias or "neutral").strip().lower()
    reg = str(regime or "").strip().upper()
    blocked_bias = _blocked_btc_biases()
    blocked_reg = _blocked_regimes()

    if bias in blocked_bias:
        return False, f"btc_bias={bias}"
    if _require_bullish_btc() and bias != "bullish":
        return False, f"btc_not_bullish={bias}"
    if reg and reg in blocked_reg:
        return False, f"regime={reg}"

    if breadth_ratio is not None:
        floor = _min_breadth()
        if _f(breadth_ratio) + 1e-9 < floor:
            return False, f"breadth={_f(breadth_ratio):.3f}<{floor:.3f}"

    min_sc = _min_score()
    if score is None:
        return False, "score_pending"
    if _f(score) + 1e-9 < min_sc:
        return False, f"score={_f(score):.2f}<{min_sc:.2f}"

    return True, (
        f"exception_ok score={_f(score):.2f} btc={bias} regime={reg or 'n/a'}"
    )


def pair_loss_attention_entry_blocked(
    pair: str,
    *,
    score: float | None = None,
    btc_bias: str = "neutral",
    regime: str = "",
    breadth_ratio: float | None = None,
) -> tuple[bool, str]:
    """True when pair is on watchlist and exception conditions are not met."""
    if not is_pair_loss_attention(pair):
        return False, ""
    base = _pair_base(pair)
    if _REGISTRY_PATH.is_file():
        try:
            raw = json.loads(_REGISTRY_PATH.read_text(encoding="utf-8"))
            meta = dict((raw.get("pairs") or {})).get(base, {})
            if isinstance(meta, dict) and bool(meta.get("hard_block")):
                reason = f"pair_loss_attention:hard_block_after_hard_stop"
                log.warning("[PAIR_LOSS_ATTENTION] HARD_BLOCK pair=%s", _normalize_pair(pair))
                return True, reason
        except Exception:
            pass
    allowed, detail = evaluate_attention_exception(
        pair,
        score=score,
        btc_bias=btc_bias,
        regime=regime,
        breadth_ratio=breadth_ratio,
    )
    norm = _normalize_pair(pair)
    if allowed:
        log.info("[PAIR_LOSS_ATTENTION] ALLOW pair=%s %s", norm, detail)
        return False, ""
    reason = f"pair_loss_attention:{detail}"
    log.warning("[PAIR_LOSS_ATTENTION] BLOCK pair=%s %s", norm, detail)
    return True, reason


def pair_loss_attention_skip_screening(
    pair: str,
    *,
    btc_bias: str = "neutral",
    regime: str = "",
    breadth_ratio: float | None = None,
) -> tuple[bool, str]:
    """
    Early screening skip when tape cannot satisfy exception (score checked later).
    """
    if not is_pair_loss_attention(pair):
        return False, ""
    base = _pair_base(pair)
    if _REGISTRY_PATH.is_file():
        try:
            raw = json.loads(_REGISTRY_PATH.read_text(encoding="utf-8"))
            meta = dict((raw.get("pairs") or {})).get(base, {})
            if isinstance(meta, dict) and bool(meta.get("hard_block")):
                return True, "pair_loss_attention:hard_block_after_hard_stop"
        except Exception:
            pass
    allowed, detail = evaluate_attention_exception(
        pair,
        score=None,
        btc_bias=btc_bias,
        regime=regime,
        breadth_ratio=breadth_ratio,
    )
    if allowed:
        return False, ""
    if detail == "score_pending":
        return False, ""
    norm = _normalize_pair(pair)
    reason = f"pair_loss_attention_screen:{detail}"
    log.info("[PAIR_LOSS_ATTENTION] SKIP_SCREEN pair=%s %s", norm, detail)
    return True, reason


def apply_pair_loss_attention_trace_gate(trace: dict[str, Any]) -> dict[str, Any]:
    """Clear execution flags when loss-attention exception is not met."""
    pair = str(trace.get("pair") or "")
    if not pair or not is_pair_loss_attention(pair):
        return trace
    score = trace.get("final_edge_score")
    if score is None:
        score = trace.get("execution_confidence")
    btc_bias = str(trace.get("_btc_bias") or trace.get("btc_bias") or "neutral")
    regime = str(trace.get("regime") or "")
    breadth = trace.get("breadth_ratio")
    blocked, reason = pair_loss_attention_entry_blocked(
        pair,
        score=_f(score) if score is not None else None,
        btc_bias=btc_bias,
        regime=regime,
        breadth_ratio=_f(breadth) if breadth is not None else None,
    )
    if not blocked:
        adj = pair_loss_attention_execution_adjustments(pair)
        sm = _f(adj.get("size_mult"), 1.0)
        if 0 < sm < 1.0:
            cur = _f(trace.get("size_mult"), 1.0)
            trace["size_mult"] = max(
                float(getattr(config, "EXEC_SIZE_FLOOR", 0.12) or 0.12),
                cur * sm,
            )
            trace["edge_size_multiplier"] = trace["size_mult"]
            trace["pair_loss_attention"] = adj.get("log_note") or ""
        return trace
    trace["execution_allowed"] = False
    trace["live_allow"] = False
    trace["reject_reason"] = reason
    trace["reject_layer"] = "pair_loss_attention"
    trace["dominant_reject"] = "pair_loss_attention"
    return trace
