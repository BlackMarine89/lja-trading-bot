"""
CONSENSUS_REJECTION_FORENSIC_V1 — structured reject attribution for tuning.

Persists one row per screened pair evaluation to data/live/consensus_forensic.jsonl
and provides helpers for offline replay via scripts/consensus_rejection_forensic.py.
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any

import config

log = logging.getLogger(__name__)

_FORENSIC_PATH = Path(__file__).resolve().parents[2] / "data" / "live" / "consensus_forensic.jsonl"
_FORENSIC_CAP = 500


def _f(x: Any, d: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def forensic_path() -> Path:
    return _FORENSIC_PATH


def _btc_penalty_points(trace: dict[str, Any], btc_bias: str = "") -> float:
    bd = trace.get("consensus_breakdown") or {}
    specs = bd.get("specialists") or {}
    btc = specs.get("btc") or {}
    if btc:
        score = _f(btc.get("score"), 0.85)
        weighted = _f(btc.get("weighted"))
        w = _f(btc.get("weight"), 0.10)
        perfect = w  # contrib 1.0 → weighted = w when w_sum=1
        return round(-(perfect - weighted) * 100.0, 1)
    b = str(btc_bias or trace.get("_btc_bias") or "neutral").lower()
    if b in ("bearish", "bear"):
        return -6.0
    if b in ("bullish", "bull"):
        return 0.0
    return -1.5


def _vol_penalty_points(trace: dict[str, Any]) -> float:
    bd = trace.get("consensus_breakdown") or {}
    specs = bd.get("specialists") or {}
    return round(_f(specs.get("atr_vol_penalty") or bd.get("atr_vol_penalty")), 1)


def _mce_score(trace: dict[str, Any]) -> float:
    specs = (trace.get("specialists") or {}).get("mce") or {}
    if specs:
        return round(_f(specs.get("score")), 3)
    return round(_f(trace.get("structure_score")), 3)


def _memory_score(trace: dict[str, Any]) -> float:
    specs = (trace.get("specialists") or {}).get("memory") or {}
    if specs:
        return round(_f(specs.get("historical_edge"), 0.5), 3)
    return round(_f(trace.get("historical_confidence"), 0.5), 3)


def _liquidity_score(trace: dict[str, Any]) -> float:
    specs = (trace.get("specialists") or {}).get("liquidity") or {}
    if specs:
        return round(_f(specs.get("execution_quality")), 3)
    pre = trace.get("_predictive_pre") or {}
    return round(_f(trace.get("execution_quality"), _f(pre.get("execution_quality_prediction"), 0.5)), 3)


def _normalize_reject(raw: str) -> str:
    r = str(raw or "").strip().upper()
    if not r or r == "-":
        return "UNKNOWN"
    if "SLTP" in r or "SLTP_FAILED" in r or r == "INVALID_SLTP":
        return "SLTP_FAILED"
    if "RR" in r and ("LOW" in r or "TOO" in r):
        return "RR_TOO_LOW"
    if "EDGE" in r and "BELOW" in r:
        return "EDGE_BELOW_MINIMUM"
    if "EXEC" in r or "LIVE_SCORE" in r or "EXECUTION_GATE" in r:
        return "EXECUTION_GATE"
    if "BTC" in r or "BEARISH" in r:
        return "BTC_CONFLICT"
    if "CONSENSUS" in r and "BELOW" in r:
        return "CONSENSUS_BELOW_MIN"
    if "EARLY" in r or "SCREEN" in r or "PIPELINE" in r:
        return r.replace(" ", "_")[:40]
    if "SPREAD" in r or "ORDERBOOK" in r or "LIQ" in r:
        return "LIQUIDITY"
    if "GENERATE_SIGNAL" in r or r == "BELOW_THRESHOLD":
        return "SIGNAL_NONE"
    return r.replace(" ", "_")[:40]


def _reached_execution_gate(dt: dict[str, Any]) -> bool:
    """True when evaluate_execution_gate (or adaptive path) ran on a built signal."""
    if dt.get("execution_qualified") is True:
        return True
    if dt.get("adaptive_execution") is not None:
        return True
    if dt.get("execution_tier"):
        return True
    if str(dt.get("reject_layer") or "") == "execution_gate":
        return True
    if str(dt.get("dominant_reject") or "").strip():
        return True
    rr = str(dt.get("reject_reason") or "").strip()
    if rr and rr not in ("", "execution_gate"):
        return True
    return False


def classify_reject_reason(
    *,
    trace: dict[str, Any] | None,
    entry_analysis: dict[str, Any] | None = None,
    qualified: bool = False,
    fallback_diag: dict[str, Any] | None = None,
) -> str:
    """Map evaluation outcome to a canonical reject bucket."""
    if qualified:
        return "QUALIFIED"

    ea = entry_analysis or {}
    fb = fallback_diag or {}
    dt = trace or {}

    if fb.get("reject"):
        return _normalize_reject(str(fb["reject"]))
    if fb.get("sltp_stage") and str(fb.get("sltp_stage")) not in ("ok", ""):
        return _normalize_reject(str(fb["sltp_stage"]))

    if not dt:
        reason = str(ea.get("reason") or "")
        if reason:
            return _normalize_reject(reason)
        return "EARLY_SCREEN_FAIL"

    if not dt.get("proceed_to_signal"):
        raw = str(dt.get("reject_reason") or dt.get("reject_layer") or "PIPELINE_REJECT")
        return _normalize_reject(raw)

    if dt.get("execution_allowed") or dt.get("live_allow"):
        return "QUALIFIED"

    cs = _f(dt.get("consensus_score"))
    min_fb = _f(getattr(config, "CONSENSUS_FALLBACK_MIN_SCORE", 55.0))

    if not _reached_execution_gate(dt):
        ok, fb_reason = _fallback_eligible(dt)
        if not ok and (dt.get("consensus_pass") or cs + 1e-9 >= min_fb):
            return _normalize_reject(fb_reason)
        ea_reason = str(ea.get("reason") or "")
        if ea_reason:
            return _normalize_reject(ea_reason)
        if str(fb.get("reject") or "") in ("sltp_failed", "rr_too_low"):
            return _normalize_reject(str(fb["reject"]))
        if dt.get("consensus_pass") or cs + 1e-9 >= min_fb:
            return "SIGNAL_NONE"
        raw = str(dt.get("reject_reason") or "")
        if raw:
            return _normalize_reject(raw)
        return "SIGNAL_NONE"

    exec_block = str(
        dt.get("reject_reason")
        or dt.get("live_score_block_detail")
        or dt.get("dominant_reject")
        or ""
    )
    if exec_block:
        return _normalize_reject(exec_block)
    return "EXECUTION_GATE"


def _fallback_eligible(decision_ctx: dict[str, Any]) -> tuple[bool, str]:
    from core.intelligence.consensus_signal_fallback import fallback_eligible

    return fallback_eligible(decision_ctx)


def build_forensic_row(
    *,
    pair: str,
    trace: dict[str, Any] | None = None,
    btc_bias: str = "",
    entry_analysis: dict[str, Any] | None = None,
    qualified: bool = False,
    fallback_diag: dict[str, Any] | None = None,
    signal: Any = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    dt = dict(trace or {})
    reject = classify_reject_reason(
        trace=dt,
        entry_analysis=entry_analysis,
        qualified=qualified,
        fallback_diag=fallback_diag,
    )
    blocked_by: list[str] = []
    if _reached_execution_gate(dt) and not qualified:
        try:
            from core.intelligence.execution_gate_forensic import diagnose_execution_gate_blocks

            blocked_by = diagnose_execution_gate_blocks(
                dt, signal=signal, entry_analysis=entry_analysis
            )
        except Exception:
            blocked_by = list(dt.get("execution_gate_blocks") or [])

    row = {
        "ts": time.time(),
        "pair": str(pair or "").upper(),
        "consensus": round(_f(dt.get("consensus_score")), 1),
        "edge": round(_f(dt.get("final_edge_score")), 3),
        "live_score": round(_f(dt.get("final_live_score")), 2),
        "btc_penalty": _btc_penalty_points(dt, btc_bias),
        "vol_penalty": _vol_penalty_points(dt),
        "mce": _mce_score(dt),
        "memory": _memory_score(dt),
        "liquidity": _liquidity_score(dt),
        "btc_bias": str(btc_bias or dt.get("_btc_bias") or ""),
        "regime": str(dt.get("regime") or ""),
        "grade": str(dt.get("trade_grade") or ""),
        "reject_reason": reject,
        "reject_detail": str(dt.get("reject_reason") or ""),
        "dominant_reject": str(dt.get("dominant_reject") or ""),
        "live_threshold": round(_f(dt.get("live_score_threshold")), 2),
        "blocked_by": blocked_by,
        "qualified": bool(qualified),
    }
    if fallback_diag:
        row["fallback_diag"] = dict(fallback_diag)
    if extra:
        row.update(extra)
    return row


def append_forensic_row(row: dict[str, Any]) -> None:
    """Append one forensic row; trim file to last N lines."""
    try:
        path = forensic_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, default=str) + "\n")
        _trim_forensic_file(path, _FORENSIC_CAP)
    except Exception as exc:
        log.debug("forensic append failed: %s", exc)


def _trim_forensic_file(path: Path, cap: int) -> None:
    try:
        if not path.exists():
            return
        lines = path.read_text(encoding="utf-8").splitlines()
        if len(lines) <= cap:
            return
        path.write_text("\n".join(lines[-cap:]) + "\n", encoding="utf-8")
    except Exception:
        pass


def read_recent_forensic(n: int = 100) -> list[dict[str, Any]]:
    path = forensic_path()
    if not path.exists():
        return []
    lines = path.read_text(encoding="utf-8").splitlines()
    out: list[dict[str, Any]] = []
    for line in lines[-n:]:
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def record_pair_forensic(
    *,
    pair: str,
    engine: Any,
    btc_bias: str = "",
    qualified: bool = False,
    fallback_diag: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build + persist forensic row from engine caches after pair evaluation."""
    dt_cache = getattr(engine, "_decision_by_pair", {}) or {}
    trace = dict(dt_cache.get(pair) or {})
    try:
        from strategy import get_last_entry_analysis

        ea = dict(get_last_entry_analysis() or {})
        if str(ea.get("pair") or "").upper() != str(pair).upper():
            ea = {}
    except Exception:
        ea = {}

    row = build_forensic_row(
        pair=pair,
        trace=trace,
        btc_bias=btc_bias,
        entry_analysis=ea,
        qualified=qualified,
        fallback_diag=fallback_diag,
    )
    append_forensic_row(row)
    return row


def format_forensic_table(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "No forensic rows."

    hdr = (
        f"{'PAIR':14s} {'CONS':>5s} {'EDGE':>5s} {'BTC_P':>6s} {'VOL_P':>6s} "
        f"{'MCE':>5s} {'MEM':>5s} {'LIQ':>5s} {'REJECT':24s}"
    )
    lines = [hdr, "-" * len(hdr)]
    for r in rows:
        lines.append(
            f"{str(r.get('pair','')):14s} "
            f"{r.get('consensus', 0):5.1f} "
            f"{r.get('edge', 0):5.3f} "
            f"{r.get('btc_penalty', 0):6.1f} "
            f"{r.get('vol_penalty', 0):6.1f} "
            f"{r.get('mce', 0):5.3f} "
            f"{r.get('memory', 0):5.3f} "
            f"{r.get('liquidity', 0):5.3f} "
            f"{str(r.get('reject_reason','')):24s}"
        )
    return "\n".join(lines)


def reject_reason_summary(rows: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for r in rows:
        k = str(r.get("reject_reason") or "UNKNOWN")
        counts[k] = counts.get(k, 0) + 1
    return dict(sorted(counts.items(), key=lambda x: -x[1]))
