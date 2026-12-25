
def trend_score_pass(
    score: int,
    threshold: int
):
    '''
    FIX:
    score=1 should PASS threshold=1
    '''

    return score >= threshold


def valid_ema_structure(
    ema50,
    ema200
):
    '''
    DOGE EMA corruption defense.
    '''

    try:
        ema50 = float(ema50)
        ema200 = float(ema200)

        if ema50 == 0 or ema200 == 0:
            return True

        return ema50 >= ema200

    except:
        return True


def safe_trend_filter(ema50, ema200):
    '''
    Unified EMA protection.
    Prevents corrupted EMA states from blocking trades.
    '''
    try:
        ema50 = float(ema50)
        ema200 = float(ema200)

        if ema50 <= 0 or ema200 <= 0:
            return True

        return ema50 >= ema200

    except Exception:
        return True
