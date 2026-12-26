"""Shared test fixtures."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

import pytest

from breezy_bot.config import RiskPolicy
from breezy_bot.core import OrderIntent, OrderType, Side, ZERO
from breezy_bot.marketdata import synthetic_candles
from breezy_bot.risk.engine import RiskContext

NOW = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def policy() -> RiskPolicy:
    return RiskPolicy(
        max_order_notional=Decimal("20000"),
        min_order_notional=Decimal("10"),
        price_collar_pct=Decimal("1.0"),
        max_orders_per_minute=10,
        max_open_orders=10,
        max_position_notional_per_symbol=Decimal("10000"),
        max_gross_exposure=Decimal("25000"),
        max_position_pct_equity=Decimal("50"),
        leverage_limit=Decimal("1"),
        max_daily_loss_pct=Decimal("2"),
        max_drawdown_pct=Decimal("10"),
        max_data_age_seconds=Decimal("5"),
        allowed_symbols=["BTC/USDT", "ETH/USDT"],
        allowed_venues=["paper", "binance"],
    )


@pytest.fixture
def candles():
    return synthetic_candles(symbol="BTC/USDT", n=500, seed=7)


def make_ctx(**overrides) -> RiskContext:
    base = dict(
        now=NOW,
        equity=Decimal("10000"),
        peak_equity=Decimal("10000"),
        day_start_equity=Decimal("10000"),
        daily_pnl=Decimal("0"),
        positions={},
        last_prices={"BTC/USDT": Decimal("50000")},
        last_price_ts={"BTC/USDT": NOW},
        open_orders_count=0,
        open_orders_notional=ZERO,
        orders_last_minute=0,
        venue_healthy=True,
        market_data_ok=True,
    )
    base.update(overrides)
    return RiskContext(**base)


def buy_intent(qty="0.05", price=None, **kwargs) -> OrderIntent:
    ot = OrderType.LIMIT if price is not None else OrderType.MARKET
    return OrderIntent(
        symbol=kwargs.pop("symbol", "BTC/USDT"), side=kwargs.pop("side", Side.BUY),
        qty=Decimal(qty), order_type=ot,
        price=Decimal(price) if price is not None else None,
        venue=kwargs.pop("venue", "paper"), strategy_id=kwargs.pop("strategy_id", "test"),
        **kwargs,
    )
