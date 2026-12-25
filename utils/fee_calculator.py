
def estimate_roundtrip_fee_pct(
    maker_fee=0.001,
    taker_fee=0.001,
    slippage_pct=0.0005
):

    total = (
        maker_fee +
        taker_fee +
        slippage_pct
    )

    return round(total * 100, 3)


def dynamic_atr_threshold(
    friction_pct: float,
    regime_multiplier: float = 1.0
):

    base_threshold = friction_pct * regime_multiplier

    return max(base_threshold, 0.18)
