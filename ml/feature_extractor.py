
def build_feature_payload(
    pair,
    regime,
    trend_score,
    volume_ratio,
    atr,
    rsi,
    spread_pct,
    btc_bias,
):
    return {
        "pair": pair,
        "regime": regime,
        "trend_score": trend_score,
        "volume_ratio": volume_ratio,
        "atr_pct": atr,
        "rsi": rsi,
        "spread_pct": spread_pct,
        "btc_bias": btc_bias,
    }
