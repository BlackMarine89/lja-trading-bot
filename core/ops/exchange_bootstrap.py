"""
Exchange startup validation and operator visibility (Bybit migration hardening).

No trading, strategy, ML, or risk-threshold changes.
"""

from __future__ import annotations

import logging
import sys

import config

log = logging.getLogger(__name__)

_ALLOWED_EXCHANGES = frozenset({"bybit", "binance"})


def validate_exchange_or_exit() -> str:
    """Abort startup if EXCHANGE is not supported."""
    ex = str(getattr(config, "EXCHANGE", "binance") or "binance").strip().lower()
    if ex not in _ALLOWED_EXCHANGES:
        log.critical(
            "[EXCHANGE_INVALID] exchange=%r allowed=%s — aborting startup",
            ex,
            sorted(_ALLOWED_EXCHANGES),
        )
        sys.exit(1)
    return ex


def emit_exchange_validated() -> None:
    log.info(
        "[EXCHANGE_VALIDATED] exchange=%s quote_asset=%s",
        str(getattr(config, "EXCHANGE", "")).lower(),
        str(getattr(config, "QUOTE_ASSET", "")).upper(),
    )


def warn_credential_mismatch() -> None:
    """Warn when live mode is on but exchange credentials are missing."""
    if str(getattr(config, "TRADING_MODE", "")).lower() != "live":
        return
    ex = str(getattr(config, "EXCHANGE", "") or "").strip().lower()
    if ex == "binance":
        ok = bool(getattr(config, "BINANCE_API_KEY", "") and getattr(config, "BINANCE_SECRET_KEY", ""))
        if not ok:
            log.warning(
                "[EXCHANGE_CREDENTIAL_WARN] TRADING_MODE=live but "
                "BINANCE_API_KEY/BINANCE_SECRET_KEY missing"
            )
    elif ex == "bybit":
        ok = bool(getattr(config, "BYBIT_API_KEY", "") and getattr(config, "BYBIT_SECRET_KEY", ""))
        if not ok:
            log.warning(
                "[EXCHANGE_CREDENTIAL_WARN] TRADING_MODE=live but "
                "BYBIT_API_KEY/BYBIT_SECRET_KEY missing"
            )


def emit_correlation_groups() -> None:
    high = getattr(config, "CORR_GROUP_HIGH", set()) or set()
    medium = getattr(config, "CORR_GROUP_MEDIUM", set()) or set()
    alt = getattr(config, "CORR_GROUP_ALT", set()) or set()
    n_pairs = len(high) + len(medium) + len(alt)
    log.info(
        "[CORRELATION_GROUPS] exchange=%s quote=%s groups=3 pairs=%s "
        "high_n=%s medium_n=%s alt_n=%s",
        str(getattr(config, "EXCHANGE", "")).lower(),
        str(getattr(config, "QUOTE_ASSET", "")).upper(),
        n_pairs,
        len(high),
        len(medium),
        len(alt),
    )


def emit_bybit_env_audit() -> None:
    ex = str(getattr(config, "EXCHANGE", "binance") or "binance").strip().lower()
    quote = str(getattr(config, "QUOTE_ASSET", "USDT") or "USDT").upper()
    precision_source = "ccxt_markets"
    min_notional_mode = "exchange_metadata_with_config_fallback"
    try:
        from ui.utils.currency_display import currency_label as _ccy

        dashboard_currency = _ccy()
    except Exception:
        dashboard_currency = quote
    tag = "BINANCE_ENV_AUDIT" if ex == "binance" else "BYBIT_ENV_AUDIT"
    log.info(
        "[%s] exchange=%s quote_asset=%s precision_source=%s "
        "correlation_groups=quote_aware min_notional_mode=%s dashboard_currency=%s",
        tag,
        ex,
        quote,
        precision_source,
        min_notional_mode,
        dashboard_currency,
    )


def run_exchange_startup_audit() -> str:
    """Full startup exchange audit — call once from main() before trading loop."""
    ex = validate_exchange_or_exit()
    emit_exchange_validated()
    warn_credential_mismatch()
    emit_correlation_groups()
    emit_bybit_env_audit()
    return ex
