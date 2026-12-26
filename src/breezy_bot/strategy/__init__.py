from .base import STRATEGIES, make_strategy
from .builtin import (
    AvellanedaStoikovStrategy, BuyAndHoldStrategy, MeanReversionStrategy,
    RegimeTrendStrategy, VolatilityTargetedTrendStrategy,
)

__all__ = [
    "STRATEGIES", "make_strategy", "BuyAndHoldStrategy", "VolatilityTargetedTrendStrategy",
    "RegimeTrendStrategy", "MeanReversionStrategy", "AvellanedaStoikovStrategy",
]
