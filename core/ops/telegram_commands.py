"""
Telegram bot commands — on-demand /status, /report, /daily, /positions.

Polls getUpdates from the main loop (best-effort, non-blocking).
Only TELEGRAM_CHAT_ID may issue commands.
"""

from __future__ import annotations

import json
import logging
import os
import time
import urllib.parse
import urllib.request
from typing import Any

import config

from core.ops.telegram_notifier import (
    format_daily_report,
    format_status_report,
    send_telegram_message,
    telegram_enabled,
    _escape,
)

log = logging.getLogger(__name__)

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_OFFSET_FILE = os.path.join(_REPO_ROOT, "data", "ops", "telegram_poll_offset.json")

_HELP_TEXT = (
    "🤖 <b>Jarvis Trading Bot</b>\n\n"
    "<b>Perintah:</b>\n"
    "/status — equity, cash, utilization\n"
    "/report — status + posisi terbuka\n"
    "/daily — laporan trading hari ini\n"
    "/positions — daftar posisi open\n"
    "/arm_sltp — pasang TP/SL di Bybit (manual / mati listrik)\n"
    "/disarm_sltp — lepas TP/SL exchange manual\n"
    "/sltp_status — status proteksi exchange\n"
    "(Restart: auto-arm saat bot mati, auto-disarm saat bot hidup lagi)\n"
    "(UPS: auto-arm saat baterai, /disarm_sltp saat listrik normal jika bot tetap jalan)\n"
    "/help — menu ini"
)


def _commands_enabled() -> bool:
    return telegram_enabled() and bool(
        getattr(config, "TELEGRAM_COMMANDS_ENABLED", True)
    )


def _allowed_chat(chat_id: Any) -> bool:
    allowed = str(getattr(config, "TELEGRAM_CHAT_ID", "") or "").strip()
    return allowed and str(chat_id) == allowed


def _load_offset() -> int:
    try:
        if os.path.isfile(_OFFSET_FILE):
            with open(_OFFSET_FILE, encoding="utf-8") as fh:
                data = json.load(fh)
            return int(data.get("offset") or 0)
    except Exception:
        pass
    return 0


def _save_offset(offset: int) -> None:
    try:
        os.makedirs(os.path.dirname(_OFFSET_FILE), exist_ok=True)
        with open(_OFFSET_FILE, "w", encoding="utf-8") as fh:
            json.dump({"offset": int(offset), "updated_at": time.time()}, fh)
    except Exception as exc:
        log.debug("[TELEGRAM_CMD] offset save failed: %s", exc)


def _fetch_updates(offset: int) -> list[dict[str, Any]]:
    token = str(getattr(config, "TELEGRAM_BOT_TOKEN", "") or "").strip()
    params = urllib.parse.urlencode({"offset": offset, "timeout": 0, "limit": 20})
    url = f"https://api.telegram.org/bot{token}/getUpdates?{params}"
    timeout = float(getattr(config, "TELEGRAM_HTTP_TIMEOUT_S", 12.0) or 12.0)
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        raw = json.loads(resp.read().decode("utf-8"))
    if not raw.get("ok"):
        return []
    return [r for r in (raw.get("result") or []) if isinstance(r, dict)]


def _command_text(message: dict[str, Any]) -> str:
    text = str(message.get("text") or "").strip()
    if not text.startswith("/"):
        return ""
    cmd = text.split()[0].split("@")[0].lower()
    return cmd


def _portfolio_snapshot(
    engine: Any,
    risk: Any,
    *,
    cycle: int,
    equity: float,
    cash: float,
) -> dict[str, Any]:
    from core.ops.startup_lifecycle import trading_active
    from execution import _unwrap_position

    notional = 0.0
    rows: list[dict[str, Any]] = []
    for raw in getattr(engine, "open_positions", []) or []:
        p = _unwrap_position(raw) or raw
        if p is None:
            continue
        pair = str(getattr(p, "pair", "") or "")
        ep = float(getattr(p, "entry_price", 0) or 0)
        qty = abs(float(getattr(p, "qty", 0) or 0))
        n = ep * qty
        notional += n
        rows.append(
            {
                "pair": pair,
                "notional": n,
                "strategy": str(getattr(p, "strategy_name", "") or ""),
                "regime": str(getattr(p, "regime", "") or ""),
            }
        )
    eq = max(float(equity or 0), 1.0)
    util = (notional / eq) * 100.0
    pnl_q, pnl_p = 0.0, 0.0
    try:
        capital = getattr(engine, "_dashboard_capital", None)
        if capital is not None and equity > 0:
            pnl_q, pnl_p = capital.true_pnl(float(equity))
    except Exception:
        pass
    return {
        "cycle": int(cycle),
        "equity": float(equity or 0),
        "cash": float(cash or 0),
        "open_positions": len(rows),
        "capital_util_pct": util,
        "trading_active": trading_active(engine),
        "pnl_quote": float(pnl_q),
        "pnl_pct": float(pnl_p),
        "positions": sorted(rows, key=lambda r: -r["notional"]),
    }


def format_positions_report(positions: list[dict[str, Any]]) -> str:
    if not positions:
        return "📂 <b>Positions</b>\nTidak ada posisi terbuka."
    lines = [f"📂 <b>Positions</b> ({len(positions)})"]
    for row in positions[:15]:
        pair = _escape(row.get("pair", ""))
        n = float(row.get("notional") or 0)
        strat = _escape(row.get("strategy") or "-")
        lines.append(f"• {pair} ${n:,.2f} ({strat})")
    if len(positions) > 15:
        lines.append(f"… +{len(positions) - 15} lainnya")
    return "\n".join(lines)


def format_full_report(snap: dict[str, Any]) -> str:
    status = format_status_report(
        cycle=int(snap.get("cycle") or 0),
        equity=float(snap.get("equity") or 0),
        cash=float(snap.get("cash") or 0),
        open_positions=int(snap.get("open_positions") or 0),
        capital_util_pct=float(snap.get("capital_util_pct") or 0),
        trading_active=bool(snap.get("trading_active")),
        pnl_quote=float(snap.get("pnl_quote") or 0),
        pnl_pct=float(snap.get("pnl_pct") or 0),
    )
    pos = format_positions_report(snap.get("positions") or [])
    return f"{status}\n\n{pos}"


def _reply_help() -> None:
    send_telegram_message(_HELP_TEXT)


def _reply_daily() -> None:
    try:
        from core.recovery.trade_memory import compute_daily_summary

        summary = compute_daily_summary()
        send_telegram_message(format_daily_report(summary))
    except Exception as exc:
        send_telegram_message(f"⚠️ Daily report gagal: {_escape(exc)}")


def _handle_command(
    cmd: str,
    *,
    engine: Any,
    risk: Any,
    cycle: int,
    equity: float,
    cash: float,
) -> None:
    snap = _portfolio_snapshot(engine, risk, cycle=cycle, equity=equity, cash=cash)
    if cmd in ("/start", "/help"):
        _reply_help()
    elif cmd == "/status":
        send_telegram_message(
            format_status_report(
                cycle=snap["cycle"],
                equity=snap["equity"],
                cash=snap["cash"],
                open_positions=snap["open_positions"],
                capital_util_pct=snap["capital_util_pct"],
                trading_active=snap["trading_active"],
                pnl_quote=snap["pnl_quote"],
                pnl_pct=snap["pnl_pct"],
            )
        )
    elif cmd == "/report":
        send_telegram_message(format_full_report(snap))
    elif cmd == "/daily":
        _reply_daily()
    elif cmd in ("/positions", "/pos"):
        send_telegram_message(format_positions_report(snap.get("positions") or []))
    elif cmd in ("/arm_sltp", "/armsltp"):
        from core.exchange.bybit_exchange_sltp import arm_exchange_sltp, format_arm_result_message

        result = arm_exchange_sltp(engine=engine, source="telegram")
        send_telegram_message(format_arm_result_message(result))
    elif cmd in ("/disarm_sltp", "/disarmsltp"):
        from core.exchange.bybit_exchange_sltp import disarm_exchange_sltp

        result = disarm_exchange_sltp()
        n = int(result.get("disarmed") or 0)
        send_telegram_message(
            f"✅ Exchange SL/TP dilepas ({n} pair).\nBot kembali mengelola exit software."
        )
    elif cmd in ("/sltp_status", "/sltp"):
        from core.exchange.bybit_exchange_sltp import format_sltp_status_message

        send_telegram_message(format_sltp_status_message())
    else:
        send_telegram_message(
            f"Perintah tidak dikenal: {_escape(cmd)}\nKetik /help untuk menu."
        )


def poll_telegram_commands(
    engine: Any,
    risk: Any,
    *,
    cycle: int = 0,
    equity: float = 0.0,
    cash: float = 0.0,
) -> int:
    """
    Poll Telegram for commands. Returns number of commands handled.
    Never raises.
    """
    if not _commands_enabled():
        return 0
    offset = _load_offset()
    try:
        updates = _fetch_updates(offset)
    except Exception as exc:
        log.debug("[TELEGRAM_CMD] poll failed: %s", exc)
        return 0
    handled = 0
    next_offset = offset
    for upd in updates:
        uid = int(upd.get("update_id") or 0)
        next_offset = max(next_offset, uid + 1)
        msg = upd.get("message") or upd.get("edited_message") or {}
        if not isinstance(msg, dict):
            continue
        chat = msg.get("chat") or {}
        if not _allowed_chat(chat.get("id")):
            continue
        cmd = _command_text(msg)
        if not cmd:
            continue
        try:
            _handle_command(
                cmd,
                engine=engine,
                risk=risk,
                cycle=cycle,
                equity=equity,
                cash=cash,
            )
            handled += 1
            log.info("[TELEGRAM_CMD] handled %s chat=%s", cmd, chat.get("id"))
        except Exception as exc:
            log.warning("[TELEGRAM_CMD] %s failed: %s", cmd, exc)
    if next_offset > offset:
        _save_offset(next_offset)
    return handled


def send_on_demand_report(
    *,
    engine: Any | None = None,
    risk: Any | None = None,
    cycle: int = 0,
    equity: float = 0.0,
    cash: float = 0.0,
    kind: str = "report",
) -> bool:
    """CLI helper — push report without polling."""
    if not telegram_enabled():
        return False
    kind = str(kind or "report").strip().lower().lstrip("/")
    if kind in ("daily", "day"):
        _reply_daily()
        return True
    if engine is None:
        send_telegram_message("⚠️ Engine tidak tersedia — gunakan perintah /report di Telegram saat bot live.")
        return False
    snap = _portfolio_snapshot(
        engine,
        risk,
        cycle=cycle,
        equity=equity,
        cash=cash,
    )
    if kind in ("status", "stat"):
        return send_telegram_message(format_status_report(**{
            k: snap[k]
            for k in (
                "cycle", "equity", "cash", "open_positions",
                "capital_util_pct", "trading_active", "pnl_quote", "pnl_pct",
            )
        }))
    if kind in ("positions", "pos"):
        return send_telegram_message(format_positions_report(snap.get("positions") or []))
    return send_telegram_message(format_full_report(snap))
