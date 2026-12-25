"""
Recurring Fed / FOMC macro event windows — entry caution + dashboard warnings.

Schedule lives in ``data/fed_macro_schedule.json`` (``at_et`` = US Eastern decision
time, typically 14:00 on day two of the meeting). Update yearly; bot reads each cycle.
"""

from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

import config

log = logging.getLogger(__name__)

_REPO_ROOT = Path(__file__).resolve().parents[2]
_ET = ZoneInfo("America/New_York")
_WIB = ZoneInfo("Asia/Jakarta")

_OUTCOME_ACTIONS = frozenset({"cut", "hike", "hold"})
_OUTCOME_GUIDANCE = frozenset({"dovish", "hawkish", "neutral"})
_CRYPTO_BIAS = frozenset({"bullish", "bearish", "neutral"})


def fed_macro_enabled() -> bool:
    return bool(getattr(config, "FED_MACRO_CALENDAR_ENABLED", False))


def _schedule_path() -> Path:
    rel = str(getattr(config, "FED_MACRO_SCHEDULE_PATH", "") or "data/fed_macro_schedule.json")
    p = Path(rel)
    return p if p.is_absolute() else _REPO_ROOT / p


def _parse_event_ts(event: dict[str, Any]) -> Optional[float]:
    """Resolve announcement instant (epoch). Prefer explicit ``at_wib``, else ``at_et``."""
    wib_raw = str(event.get("at_wib") or "").strip()
    if wib_raw:
        try:
            dt = datetime.fromisoformat(wib_raw.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=_WIB)
            return dt.timestamp()
        except ValueError:
            pass
    et_raw = str(event.get("at_et") or "").strip()
    if not et_raw:
        return None
    try:
        dt = datetime.fromisoformat(et_raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=_ET)
        return dt.astimezone(_WIB).timestamp()
    except ValueError:
        return None


def load_schedule(*, reload: bool = False) -> list[dict[str, Any]]:
    """Load enabled macro events from JSON schedule."""
    path = _schedule_path()
    if not path.is_file():
        return _builtin_fomc_2026()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        log.warning("[FED_MACRO] schedule read failed %s: %s", path, exc)
        return _builtin_fomc_2026()
    events = raw.get("events") if isinstance(raw, dict) else raw
    if not isinstance(events, list):
        return _builtin_fomc_2026()
    out: list[dict[str, Any]] = []
    for ev in events:
        if not isinstance(ev, dict):
            continue
        if ev.get("enabled", True) is False:
            continue
        ts = _parse_event_ts(ev)
        if ts is None:
            continue
        out.append({**ev, "_announce_ts": ts})
    out.sort(key=lambda x: float(x.get("_announce_ts") or 0))
    return out


def _builtin_fomc_2026() -> list[dict[str, Any]]:
    """Fallback when schedule file missing — 2026 FOMC decision days 14:00 ET."""
    pre = int(getattr(config, "FED_MACRO_PRE_WINDOW_MIN", 45) or 45)
    post = int(getattr(config, "FED_MACRO_POST_WINDOW_MIN", 90) or 90)
    dates_et = [
        ("fomc-2026-01", "FOMC Jan 2026", "2026-01-29T14:00:00"),
        ("fomc-2026-03", "FOMC Mar 2026", "2026-03-19T14:00:00"),
        ("fomc-2026-05", "FOMC May 2026", "2026-05-07T14:00:00"),
        ("fomc-2026-06", "FOMC Jun 2026", "2026-06-17T14:00:00"),
        ("fomc-2026-07", "FOMC Jul 2026", "2026-07-30T14:00:00"),
        ("fomc-2026-09", "FOMC Sep 2026", "2026-09-17T14:00:00"),
        ("fomc-2026-11", "FOMC Nov 2026", "2026-11-05T14:00:00"),
        ("fomc-2026-12", "FOMC Dec 2026", "2026-12-10T14:00:00"),
    ]
    out = []
    for eid, label, at_et in dates_et:
        ts = _parse_event_ts({"at_et": at_et})
        if ts is None:
            continue
        out.append(
            {
                "id": eid,
                "kind": "fomc",
                "label": label,
                "at_et": at_et,
                "pre_min": pre,
                "post_min": post,
                "_announce_ts": ts,
            }
        )
    return out


def _window_bounds(event: dict[str, Any]) -> tuple[float, float, float]:
    announce = float(event.get("_announce_ts") or 0)
    pre = int(event.get("pre_min") or getattr(config, "FED_MACRO_PRE_WINDOW_MIN", 45) or 45)
    post = int(event.get("post_min") or getattr(config, "FED_MACRO_POST_WINDOW_MIN", 90) or 90)
    return announce - pre * 60.0, announce, announce + post * 60.0


def _warn_before_s() -> float:
    return float(getattr(config, "FED_MACRO_WARN_BEFORE_MIN", 180) or 180) * 60.0


def active_macro_window(*, now: Optional[float] = None) -> dict[str, Any]:
    """
    Nearest / active Fed macro window.

    ``phase``: idle | upcoming | pre | live | post
    """
    base: dict[str, Any] = {
        "enabled": fed_macro_enabled(),
        "active": False,
        "upcoming": False,
        "phase": "idle",
        "event_id": "",
        "label": "",
        "kind": "fomc",
        "score_delta": 0.0,
        "entries_blocked": False,
        "minutes_to_announce": None,
        "minutes_since_announce": None,
        "announce_at_wib": "",
        "window_end_wib": "",
    }
    if not fed_macro_enabled():
        return base

    now_ts = float(now or time.time())
    warn_before = _warn_before_s()
    score_delta = float(getattr(config, "FED_MACRO_SCORE_DELTA", 0.35) or 0.35)
    block_entries = bool(getattr(config, "FED_MACRO_BLOCK_NEW_ENTRIES", False))

    best_upcoming: Optional[dict[str, Any]] = None
    best_upcoming_dt = 1e18

    for ev in load_schedule():
        start, announce, end = _window_bounds(ev)
        if now_ts < start - warn_before or now_ts > end:
            if start > now_ts and start - now_ts < best_upcoming_dt:
                best_upcoming_dt = start - now_ts
                best_upcoming = ev
            continue

        ann_dt = datetime.fromtimestamp(announce, tz=_WIB)
        end_dt = datetime.fromtimestamp(end, tz=_WIB)
        base.update(
            {
                "event_id": str(ev.get("id") or ""),
                "label": str(ev.get("label") or "Fed macro event"),
                "kind": str(ev.get("kind") or "fomc"),
                "announce_at_wib": ann_dt.strftime("%Y-%m-%d %H:%M WIB"),
                "window_end_wib": end_dt.strftime("%Y-%m-%d %H:%M WIB"),
            }
        )

        if now_ts < start:
            base.update(
                {
                    "upcoming": True,
                    "phase": "upcoming",
                    "minutes_to_announce": round((announce - now_ts) / 60.0, 1),
                }
            )
            return base

        if start <= now_ts < announce:
            base.update(
                {
                    "active": True,
                    "phase": "pre",
                    "score_delta": score_delta,
                    "entries_blocked": block_entries,
                    "minutes_to_announce": round((announce - now_ts) / 60.0, 1),
                }
            )
            return base

        if announce <= now_ts <= announce + 120:
            base.update(
                {
                    "active": True,
                    "phase": "live",
                    "score_delta": score_delta,
                    "entries_blocked": block_entries,
                    "minutes_since_announce": round((now_ts - announce) / 60.0, 1),
                }
            )
            return base

        if announce < now_ts <= end:
            base.update(
                {
                    "active": True,
                    "phase": "post",
                    "score_delta": score_delta * 0.6,
                    "entries_blocked": False,
                    "minutes_since_announce": round((now_ts - announce) / 60.0, 1),
                }
            )
            return base

    if best_upcoming and best_upcoming_dt <= warn_before:
        announce = float(best_upcoming.get("_announce_ts") or 0)
        ann_dt = datetime.fromtimestamp(announce, tz=_WIB)
        base.update(
            {
                "upcoming": True,
                "phase": "upcoming",
                "event_id": str(best_upcoming.get("id") or ""),
                "label": str(best_upcoming.get("label") or "Fed macro event"),
                "minutes_to_announce": round((announce - now_ts) / 60.0, 1),
                "announce_at_wib": ann_dt.strftime("%Y-%m-%d %H:%M WIB"),
            }
        )
    return base


def _outcomes_path() -> Path:
    rel = str(getattr(config, "FED_MACRO_OUTCOMES_PATH", "") or "data/fed_macro_outcomes.json")
    p = Path(rel)
    return p if p.is_absolute() else _REPO_ROOT / p


def load_outcomes() -> dict[str, dict[str, Any]]:
    path = _outcomes_path()
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        log.warning("[FED_MACRO] outcomes read failed %s: %s", path, exc)
        return {}
    rows = raw.get("outcomes") if isinstance(raw, dict) else {}
    if not isinstance(rows, dict):
        return {}
    return {str(k): v for k, v in rows.items() if isinstance(v, dict)}


def _outcome_score_delta(outcome: dict[str, Any]) -> float:
    """Cut → easier entries (negative delta). Hike/hawkish → stricter (positive)."""
    action = str(outcome.get("action") or "hold").strip().lower()
    guidance = str(outcome.get("guidance") or "neutral").strip().lower()
    bias = str(outcome.get("crypto_bias") or "").strip().lower()

    if bias == "bullish":
        return float(getattr(config, "FED_MACRO_BULLISH_SCORE_DELTA", -0.20) or -0.20)
    if bias == "bearish":
        return float(getattr(config, "FED_MACRO_BEARISH_SCORE_DELTA", 0.25) or 0.25)

    if action == "cut":
        return float(getattr(config, "FED_MACRO_CUT_SCORE_DELTA", -0.20) or -0.20)
    if action == "hike":
        return float(getattr(config, "FED_MACRO_HIKE_SCORE_DELTA", 0.30) or 0.30)
    if action == "hold":
        if guidance == "dovish":
            return float(getattr(config, "FED_MACRO_HOLD_DOVISH_DELTA", -0.10) or -0.10)
        if guidance == "hawkish":
            return float(getattr(config, "FED_MACRO_HOLD_HAWKISH_DELTA", 0.15) or 0.15)
    return 0.0


def _outcome_announce_ts(outcome: dict[str, Any], event_id: str) -> Optional[float]:
    raw = str(outcome.get("announce_et") or outcome.get("at_et") or "").strip()
    if raw:
        ts = _parse_event_ts({"at_et": raw})
        if ts is not None:
            return ts
    for ev in load_schedule():
        if str(ev.get("id") or "") == event_id:
            return float(ev.get("_announce_ts") or 0) or None
    return None


def active_outcome_bias(*, now: Optional[float] = None) -> dict[str, Any]:
    """
    Post-FOMC reaction bias from ``data/fed_macro_outcomes.json``.

    Auto-fetches from Fed RSS / news / yfinance when enabled and announce time passed.
    Active for ``reaction_hours`` after announcement (default 48h).
    """
    base: dict[str, Any] = {
        "enabled": bool(getattr(config, "FED_MACRO_OUTCOME_BIAS_ENABLED", True)),
        "active": False,
        "event_id": "",
        "action": "",
        "guidance": "",
        "crypto_bias": "neutral",
        "score_delta": 0.0,
        "bps_change": 0,
        "rate_range": "",
        "summary": "",
        "hours_remaining": None,
        "announce_at_wib": "",
        "source": "",
        "auto_fetched": False,
    }
    if not fed_macro_enabled() or not base["enabled"]:
        base["enabled"] = False
        return base

    now_ts = float(now or time.time())
    default_hours = float(getattr(config, "FED_MACRO_REACTION_HOURS", 48) or 48)

    if bool(getattr(config, "FED_MACRO_AUTO_FETCH_ENABLED", True)):
        try:
            from core.ops.fed_macro_fetcher import maybe_refresh_outcome_for_event

            for ev in load_schedule():
                eid = str(ev.get("id") or "")
                announce = float(ev.get("_announce_ts") or 0)
                if not eid or announce <= 0:
                    continue
                if now_ts >= announce - 300 and now_ts <= announce + default_hours * 3600:
                    maybe_refresh_outcome_for_event(
                        eid,
                        announce_ts=announce,
                        announce_et=str(ev.get("at_et") or ""),
                        now=now_ts,
                    )
                    break
        except Exception:
            log.debug("[FED_MACRO] auto-fetch skipped", exc_info=True)

    best: Optional[tuple[float, dict[str, Any]]] = None

    for event_id, outcome in load_outcomes().items():
        announce = _outcome_announce_ts(outcome, event_id)
        if announce is None or now_ts < announce:
            continue
        hours = float(outcome.get("reaction_hours") or default_hours)
        end = announce + hours * 3600.0
        if now_ts > end:
            continue
        if best is None or announce > best[0]:
            best = (announce, {**outcome, "event_id": event_id, "_announce_ts": announce, "_end_ts": end})

    if best is None:
        return base

    _, oc = best
    announce = float(oc["_announce_ts"])
    end = float(oc["_end_ts"])
    ann_dt = datetime.fromtimestamp(announce, tz=_WIB)
    delta = _outcome_score_delta(oc)
    base.update(
        {
            "active": True,
            "event_id": str(oc.get("event_id") or ""),
            "action": str(oc.get("action") or "hold"),
            "guidance": str(oc.get("guidance") or "neutral"),
            "crypto_bias": str(oc.get("crypto_bias") or "neutral"),
            "score_delta": round(delta, 4),
            "bps_change": int(oc.get("bps_change") or 0),
            "rate_range": str(oc.get("rate_range") or ""),
            "summary": str(oc.get("summary") or ""),
            "hours_remaining": round(max(0.0, (end - now_ts) / 3600.0), 1),
            "announce_at_wib": ann_dt.strftime("%Y-%m-%d %H:%M WIB"),
            "source": str(oc.get("source") or ""),
            "auto_fetched": bool(oc.get("auto_fetched")),
            "fed_link": str(oc.get("fed_link") or ""),
        }
    )
    return base


def entry_score_threshold_delta(*, now: Optional[float] = None) -> tuple[float, dict[str, Any]]:
    """Positive delta = stricter entries during Fed window + post-outcome reaction."""
    win = active_macro_window(now=now)
    total = 0.0
    if win.get("active"):
        total += float(win.get("score_delta") or 0.0)

    outcome = active_outcome_bias(now=now)
    if outcome.get("active"):
        total += float(outcome.get("score_delta") or 0.0)

    merged = {**win, "outcome": outcome, "outcome_active": bool(outcome.get("active"))}
    if not win.get("active") and not outcome.get("active"):
        return 0.0, merged
    merged["score_delta"] = round(total, 4)
    return total, merged


def entries_blocked(*, now: Optional[float] = None) -> tuple[bool, str]:
    win = active_macro_window(now=now)
    if win.get("entries_blocked"):
        phase = str(win.get("phase") or "pre")
        label = str(win.get("label") or "Fed macro")
        return True, f"fed_macro_{phase}:{label}"
    return False, ""


def macro_snapshot(*, now: Optional[float] = None) -> dict[str, Any]:
    """Dashboard / runtime_state payload."""
    win = active_macro_window(now=now)
    outcome = active_outcome_bias(now=now)
    nxt = next_event(now=now)
    return {
        **win,
        "outcome": outcome,
        "next_event": nxt,
        "schedule_path": str(_schedule_path()),
        "outcomes_path": str(_outcomes_path()),
    }


def next_event(*, now: Optional[float] = None) -> Optional[dict[str, Any]]:
    now_ts = float(now or time.time())
    for ev in load_schedule():
        announce = float(ev.get("_announce_ts") or 0)
        if announce > now_ts:
            ann_dt = datetime.fromtimestamp(announce, tz=_WIB)
            return {
                "id": str(ev.get("id") or ""),
                "label": str(ev.get("label") or ""),
                "announce_at_wib": ann_dt.strftime("%Y-%m-%d %H:%M WIB"),
                "minutes_away": round((announce - now_ts) / 60.0, 1),
            }
    return None


def log_active_once_per_event(*, now: Optional[float] = None) -> None:
    """Emit one warning log when a Fed window opens (per process)."""
    if not bool(getattr(config, "FED_MACRO_LOG_ACTIVE", True)):
        return
    win = active_macro_window(now=now)
    if not win.get("active"):
        return
    eid = str(win.get("event_id") or "")
    phase = str(win.get("phase") or "")
    cache_key = f"_fed_logged_{eid}_{phase}"
    if getattr(log_active_once_per_event, cache_key, False):
        return
    setattr(log_active_once_per_event, cache_key, True)
    log.warning(
        "[FED_MACRO] %s — %s | phase=%s delta=+%.2f block_entries=%s | announce %s",
        win.get("event_id"),
        win.get("label"),
        phase,
        float(win.get("score_delta") or 0),
        win.get("entries_blocked"),
        win.get("announce_at_wib"),
    )
