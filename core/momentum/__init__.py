"""Momentum continuation intelligence (observation + adaptive governance)."""

from core.momentum.governance import apply_mce_exhaustion_governance
from core.momentum.momentum_continuation_engine import evaluate_momentum_continuation

__all__ = [
    "evaluate_momentum_continuation",
    "apply_mce_exhaustion_governance",
]
