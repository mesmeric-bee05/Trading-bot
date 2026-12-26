"""Core domain types and order state machine."""

from datetime import datetime, timezone
from decimal import Decimal

import pytest

from breezy_bot.core import (
    Candle, IllegalStateTransition, Order, OrderIntent, OrderState, OrderType, Quote, Side,
    dec, ensure_utc, floor_to_step, sha256_hex,
)


def test_dec_is_exact():
    assert dec(0.1) == Decimal("0.1")
    assert dec("2.5") + dec("0.1") == Decimal("2.6")


def test_floor_to_step():
    assert floor_to_step(Decimal("1.23456"), Decimal("0.001")) == Decimal("1.234")
    with pytest.raises(ValueError):
        floor_to_step(Decimal("1"), Decimal("0"))


def test_candle_rejects_bad_ohlc():
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    with pytest.raises(ValueError):
        Candle("BTC/USDT", now, Decimal("10"), Decimal("9"), Decimal("10"), Decimal("10"), Decimal("1"))
    with pytest.raises(ValueError):
        Candle("BTC/USDT", now, Decimal("10"), Decimal("11"), Decimal("9"), Decimal("10"), Decimal("-1"))


def test_naive_datetime_rejected():
    with pytest.raises(ValueError):
        ensure_utc(datetime(2026, 1, 1))


def test_quote_spread():
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    q = Quote("BTC/USDT", now, Decimal("99"), Decimal("101"))
    assert q.mid == Decimal("100")
    assert q.spread == Decimal("2")
    assert q.spread_bps == Decimal("200")


def test_order_state_machine_happy_path():
    intent = OrderIntent("BTC/USDT", Side.BUY, Decimal("1"))
    o = Order("c1", intent)
    o.transition(OrderState.RISK_APPROVED)
    o.transition(OrderState.SUBMITTED)
    o.transition(OrderState.ACKNOWLEDGED)
    o.transition(OrderState.PARTIALLY_FILLED)
    o.transition(OrderState.FILLED)
    assert o.is_terminal and o.state == OrderState.FILLED
    with pytest.raises(IllegalStateTransition):
        o.transition(OrderState.CANCELED)


def test_order_state_machine_illegal_from_created():
    o = Order("c2", OrderIntent("BTC/USDT", Side.BUY, Decimal("1")))
    with pytest.raises(IllegalStateTransition):
        o.transition(OrderState.FILLED)


def test_unknown_can_resolve():
    o = Order("c3", OrderIntent("BTC/USDT", Side.BUY, Decimal("1")))
    o.transition(OrderState.RISK_APPROVED)
    o.transition(OrderState.SUBMITTED)
    o.transition(OrderState.UNKNOWN)
    o.transition(OrderState.FILLED)
    assert o.state == OrderState.FILLED


def test_order_intent_validation():
    with pytest.raises(ValueError):
        OrderIntent("BTC/USDT", Side.BUY, Decimal("-1"))
    with pytest.raises(ValueError):
        OrderIntent("BTC/USDT", Side.BUY, Decimal("1"), OrderType.LIMIT, price=Decimal("0"))


def test_hash_helper_stable():
    assert sha256_hex("abc") == sha256_hex("abc")
    assert len(sha256_hex("abc")) == 64
