"""
UPS / macOS power-source guard — auto-arm exchange SL/TP on grid loss.

Uses ``pmset -g ps`` (AC vs battery/UPS). When drawing from battery:
  - arm Bybit exchange TP/SL for open positions
  - Telegram alert

When AC returns:
  - Telegram reminder to /disarm_sltp (bot resumes software exits)
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import time
from typing import Any

import config

log = logging.getLogger(__name__)

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_STATE_PATH = os.path.join(_REPO_ROOT, "data", "ops", "ups_power_state.json")


def ups_power_guard_enabled() -> bool:
    return bool(getattr(config, "UPS_POWER_GUARD_ENABLED", True))


def _state_path() -> str:
    return str(getattr(config, "UPS_POWER_STATE_PATH", _STATE_PATH) or _STATE_PATH)


def _load_state() -> dict[str, Any]:
    path = _state_path()
    try:
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def _save_state(state: dict[str, Any]) -> None:
    path = _state_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    state["updated_at"] = time.time()
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2)


def parse_pmset_line(line: str) -> tuple[str, str]:
    """
    Normalize pmset -g ps first line.

    Returns (source, raw) where source is ``ac`` or ``battery``.
    """
    raw = str(line or "").strip()
    low = raw.lower()
    if "ac power" in low or "wall power" in low:
        return "ac", raw
    if any(x in low for x in ("battery", "ups", "internal", "backup")):
        return "battery", raw
    if "drawing from" in low:
        return "battery", raw
    return "unknown", raw


def read_power_source() -> tuple[str, str]:
    """Read current macOS power source. Never raises."""
    if not ups_power_guard_enabled():
        return "unknown", ""
    try:
        proc = subprocess.run(
            ["pmset", "-g", "ps"],
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
        )
        first = (proc.stdout or "").strip().splitlines()
        line = first[0] if first else ""
        return parse_pmset_line(line)
    except Exception as exc:
        log.debug("[UPS_POWER] pmset failed: %s", exc)
        return "unknown", ""


def is_on_ac_power() -> bool:
    """True when Mac is on wall/AC power (bot should keep full exit control)."""
    source, _ = read_power_source()
    return source == "ac"


def is_on_battery_power() -> bool:
    """True when Mac draws from UPS/internal battery (grid may be out)."""
    source, _ = read_power_source()
    return source == "battery"


def _notify(msg: str) -> None:
    try:
        from core.ops.telegram_notifier import send_telegram_message

        send_telegram_message(msg)
    except Exception:
        log.debug("[UPS_POWER] telegram notify failed", exc_info=True)


def tick_ups_power_guard(*, engine: Any | None = None) -> dict[str, Any]:
    """
    Detect AC ↔ battery transitions and react.

    Safe to call from main loop or supervisor (no engine required).
    """
    if not ups_power_guard_enabled():
        return {"skipped": True, "reason": "disabled"}

    source, raw = read_power_source()
    if source == "unknown":
        return {"skipped": True, "reason": "unknown_source", "raw": raw}

    prev = _load_state()
    prev_source = str(prev.get("source") or "")
    out: dict[str, Any] = {
        "source": source,
        "raw": raw,
        "prev_source": prev_source,
        "transition": None,
    }

    if not prev_source:
        _save_state({"source": source, "raw": raw, "first_seen_at": time.time()})
        out["initialized"] = True
        return out

    if source == prev_source:
        return out

    out["transition"] = f"{prev_source}->{source}"
    log.warning("[UPS_POWER] transition %s raw=%s", out["transition"], raw)

    if prev_source == "ac" and source == "battery":
        out["action"] = "grid_loss"
        if bool(getattr(config, "UPS_POWER_ARM_EXCHANGE_SLTP", True)):
            try:
                from core.exchange.bybit_exchange_sltp import (
                    arm_exchange_sltp,
                    exchange_sltp_status,
                    format_arm_result_message,
                )

                st = exchange_sltp_status()
                if st.get("armed"):
                    out["arm"] = {"ok": True, "already_armed": True}
                    _notify(
                        "⚡ <b>UPS aktif</b> — listrik mati.\n"
                        f"Exchange SL/TP sudah <b>ARMED</b> ({st.get('pair_count', 0)} pair)."
                    )
                else:
                    result = arm_exchange_sltp(engine=engine, source="ups_battery")
                    out["arm"] = result
                    _notify(
                        "⚡ <b>UPS aktif</b> — listrik mati.\n"
                        + format_arm_result_message(result)
                    )
            except Exception as exc:
                out["arm_error"] = str(exc)
                _notify(f"⚡ UPS aktif — arm exchange SL/TP <b>gagal</b>: {exc}")
        else:
            _notify("⚡ <b>UPS aktif</b> — listrik mati. Pertimbangkan /arm_sltp.")

    elif prev_source == "battery" and source == "ac":
        out["action"] = "grid_restore"
        _notify(
            "🔌 <b>Listrik normal</b> (AC kembali).\n"
            "Bot tetap kelola exit. Kirim /disarm_sltp untuk batalkan order cadangan di Bybit.\n"
            "/sltp_status — cek proteksi exchange."
        )

    _save_state(
        {
            "source": source,
            "raw": raw,
            "last_transition": out["transition"],
            "last_transition_at": time.time(),
        }
    )
    return out
