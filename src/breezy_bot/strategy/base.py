"""Strategy registry."""

from __future__ import annotations

from typing import Any, Type

from ..core import Strategy
from .builtin import (
    AvellanedaStoikovStrategy, BuyAndHoldStrategy, MeanReversionStrategy,
    VolatilityTargetedTrendStrategy,
)

STRATEGIES: dict[str, Type[Strategy]] = {
    "buy_and_hold": BuyAndHoldStrategy,
    "vol_trend": VolatilityTargetedTrendStrategy,
    "mean_reversion": MeanReversionStrategy,
    "avellaneda_stoikov": AvellanedaStoikovStrategy,
}


def make_strategy(name: str, params: dict[str, Any] | None = None) -> Strategy:
    if name not in STRATEGIES:
        raise KeyError(f"unknown strategy {name!r}; available: {sorted(STRATEGIES)}")
    return STRATEGIES[name](params or {})
