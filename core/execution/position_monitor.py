
from core.execution.position_manager import evaluate_position

def monitor_live_position(
    pair,
    entry_price,
    current_price,
    rebound_score,
    hold_minutes,
    btc_bias="neutral",
    ema_ok=True
):

    state = evaluate_position(
        pair=pair,
        entry_price=entry_price,
        current_price=current_price,
        rebound_score=rebound_score,
        hold_minutes=hold_minutes,
        btc_bias=btc_bias,
        ema_ok=ema_ok
    )

    return {
        "pair": state.pair,
        "pnl_pct": state.pnl_pct,
        "score": state.rebound_score,
        "weak": state.weak,
        "decision": state.action
    }
