"""Risk engine: fail-closed behaviour, every limit, shadow mode, kill switch."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest

from breezy_bot.config import RiskPolicy
from breezy_bot.core import OrderIntent, OrderType, Side
from breezy_bot.risk import KillSwitch, Reason, RiskContext, RiskEngine

from conftest import NOW, buy_intent, make_ctx


def test_approves_valid_order(policy):
    eng = RiskEngine(policy)
    d = eng.evaluate(buy_intent("0.1"), make_ctx())
    assert d.approved and d.reason == Reason.APPROVED and not d.shadow_breach
    assert d.check_id


def test_rejects_max_order_notional(policy):
    eng = RiskEngine(policy)
    d = eng.evaluate(buy_intent("0.5"), make_ctx())  # 25,000 > 20,000
    assert not d.approved and d.reason == Reason.MAX_ORDER_NOTIONAL


def test_rejects_min_notional(policy):
    d = RiskEngine(policy).evaluate(buy_intent("0.0001"), make_ctx())
    assert not d.approved and d.reason == Reason.MIN_NOTIONAL


def test_rejects_price_collar(policy):
    d = RiskEngine(policy).evaluate(buy_intent("0.1", price="51000"), make_ctx())
    assert not d.approved and d.reason == Reason.PRICE_COLLAR  # +2%


def test_price_collar_accepts_within_band(policy):
    d = RiskEngine(policy).evaluate(buy_intent("0.1", price="50200"), make_ctx())
    assert d.approved


def test_stale_data_rejected(policy):
    ctx = make_ctx(last_price_ts={"BTC/USDT": NOW - timedelta(seconds=6)})
    d = RiskEngine(policy).evaluate(buy_intent("0.1"), ctx)
    assert not d.approved and d.reason == Reason.STALE_DATA


def test_missing_price_fails_closed(policy):
    ctx = make_ctx(last_prices={}, last_price_ts={})
    d = RiskEngine(policy).evaluate(buy_intent("0.1"), ctx)
    assert not d.approved and d.reason == Reason.MARKET_DATA_UNAVAILABLE


def test_market_data_flag_false_fails_closed(policy):
    d = RiskEngine(policy).evaluate(buy_intent("0.1"), make_ctx(market_data_ok=False))
    assert not d.approved and d.reason == Reason.MARKET_DATA_UNAVAILABLE


def test_unknown_equity_rejected(policy):
    d = RiskEngine(policy).evaluate(buy_intent("0.1"), make_ctx(equity=Decimal("0")))
    assert not d.approved and d.reason == Reason.EQUITY_UNKNOWN


def test_symbol_and_venue_lists(policy):
    eng = RiskEngine(policy)
    d = eng.evaluate(buy_intent("0.1", symbol="DOGE/USDT"), make_ctx())
    assert not d.approved and d.reason == Reason.SYMBOL_NOT_ALLOWED
    d = eng.evaluate(buy_intent("0.1", venue="okx"), make_ctx())
    assert not d.approved and d.reason == Reason.VENUE_NOT_ALLOWED


def test_blocked_symbol(policy):
    policy.blocked_symbols = ["BTC/USDT"]
    d = RiskEngine(policy).evaluate(buy_intent("0.1"), make_ctx())
    assert not d.approved and d.reason == Reason.SYMBOL_BLOCKED


def test_venue_unhealthy(policy):
    d = RiskEngine(policy).evaluate(buy_intent("0.1"), make_ctx(venue_healthy=False))
    assert not d.approved and d.reason == Reason.VENUE_UNHEALTHY


def test_order_rate_limit(policy):
    d = RiskEngine(policy).evaluate(buy_intent("0.1"), make_ctx(orders_last_minute=10))
    assert not d.approved and d.reason == Reason.ORDER_RATE_LIMIT


def test_max_open_orders(policy):
    d = RiskEngine(policy).evaluate(buy_intent("0.1"), make_ctx(open_orders_count=10))
    assert not d.approved and d.reason == Reason.MAX_OPEN_ORDERS


def test_daily_loss_blocks_new_entries_but_allows_reduce(policy):
    eng = RiskEngine(policy)
    # daily loss 300 > 2% of 10,000 = 200
    ctx = make_ctx(daily_pnl=Decimal("-300"), positions={"BTC/USDT": Decimal("0.1")})
    d = eng.evaluate(buy_intent("0.1"), ctx)
    assert not d.approved and d.reason == Reason.DAILY_LOSS_LIMIT
    # A sell that reduces the position is allowed.
    sell = OrderIntent("BTC/USDT", Side.SELL, Decimal("0.1"), venue="paper", strategy_id="t",
                       reduce_only=True)
    d2 = eng.evaluate(sell, ctx)
    assert d2.approved, d2.message


def test_drawdown_blocks_new_entries_but_allows_reduce(policy):
    eng = RiskEngine(policy)
    ctx = make_ctx(equity=Decimal("8800"), peak_equity=Decimal("10000"),
                   positions={"BTC/USDT": Decimal("0.1")})
    d = eng.evaluate(buy_intent("0.1"), ctx)
    assert not d.approved and d.reason == Reason.DRAWDOWN_LIMIT
    sell = OrderIntent("BTC/USDT", Side.SELL, Decimal("0.1"), venue="paper", strategy_id="t",
                       reduce_only=True)
    assert eng.evaluate(sell, ctx).approved


def test_position_limit_per_symbol(policy):
    policy.max_position_notional_per_symbol = Decimal("10000")
    ctx = make_ctx(positions={"BTC/USDT": Decimal("0.15")})  # 7,500 already
    d = RiskEngine(policy).evaluate(buy_intent("0.1"), ctx)  # -> 12,500
    assert not d.approved and d.reason == Reason.POSITION_LIMIT


def test_gross_exposure_and_equity_pct(policy):
    # equity 10,000; max_position_pct_equity 50% -> max gross 5,000
    ctx = make_ctx(positions={"ETH/USDT": Decimal("0")},
                   last_prices={"BTC/USDT": Decimal("50000"), "ETH/USDT": Decimal("3000")})
    d = RiskEngine(policy).evaluate(buy_intent("0.2"), ctx)  # 10,000 > 5,000
    assert not d.approved
    assert d.reason in {Reason.GROSS_EXPOSURE_LIMIT, Reason.LEVERAGE_LIMIT}


def test_leverage_limit(policy):
    policy.max_position_pct_equity = Decimal("100")
    policy.leverage_limit = Decimal("0.5")
    ctx = make_ctx()
    d = RiskEngine(policy).evaluate(buy_intent("0.15"), ctx)  # 7,500 > 5,000 equity*0.5
    assert not d.approved and d.reason == Reason.LEVERAGE_LIMIT


def test_kill_switch_always_wins_even_for_reduce_only(policy, tmp_path):
    ks = KillSwitch(tmp_path / "ks.json")
    ks.trigger("admin", "test halt")
    eng = RiskEngine(policy, kill_switch=ks)
    ctx = make_ctx(positions={"BTC/USDT": Decimal("0.1")})
    sell = OrderIntent("BTC/USDT", Side.SELL, Decimal("0.1"), venue="paper", strategy_id="t",
                       reduce_only=True)
    d = eng.evaluate(sell, ctx)
    assert not d.approved and d.reason == Reason.KILL_SWITCH_ACTIVE
    assert all(c.passed for c in d.checks if c.reason == Reason.KILL_SWITCH_ACTIVE) is False


def test_kill_switch_scoped_to_symbol(policy, tmp_path):
    ks = KillSwitch(tmp_path / "ks.json")
    ks.trigger("admin", "halt BTC", scope="SYMBOL", target="BTC/USDT")
    eng = RiskEngine(policy, kill_switch=ks)
    ctx = make_ctx(last_prices={"BTC/USDT": Decimal("50000"), "ETH/USDT": Decimal("3000")},
                   last_price_ts={"BTC/USDT": NOW, "ETH/USDT": NOW})
    assert not eng.evaluate(buy_intent("0.01"), ctx).approved
    eth = OrderIntent("ETH/USDT", Side.BUY, Decimal("0.1"), venue="paper", strategy_id="t")
    assert eng.evaluate(eth, ctx).approved


def test_kill_switch_fail_closed_on_corrupt_file(policy, tmp_path):
    p = tmp_path / "ks.json"
    p.write_text("{not valid json")
    ks = KillSwitch(p)
    assert ks.is_blocked()
    eng = RiskEngine(policy, kill_switch=ks)
    d = eng.evaluate(buy_intent("0.1"), make_ctx())
    assert not d.approved and d.reason == Reason.KILL_SWITCH_ACTIVE


def test_kill_switch_persists_across_instances(tmp_path):
    p = tmp_path / "ks.json"
    KillSwitch(p).trigger("admin", "halt")
    assert KillSwitch(p).is_blocked()
    KillSwitch(p).reset("admin", "done")
    assert not KillSwitch(p).is_blocked()


def test_shadow_mode_records_without_blocking(policy):
    policy.shadow_mode = True
    d = RiskEngine(policy).evaluate(buy_intent("0.5"), make_ctx())
    assert d.approved and d.shadow_breach
    assert d.reason == Reason.MAX_ORDER_NOTIONAL
    assert "shadow_reasons" in d.details


def test_decision_reports_all_failed_checks(policy):
    ctx = make_ctx(orders_last_minute=99, open_orders_count=99, venue_healthy=False)
    d = RiskEngine(policy).evaluate(buy_intent("0.5"), ctx)
    assert not d.approved
    assert {Reason.MAX_ORDER_NOTIONAL, Reason.ORDER_RATE_LIMIT, Reason.MAX_OPEN_ORDERS,
            Reason.VENUE_UNHEALTHY} <= set(d.failed_reasons)


def test_invalid_intent_construction_rejected():
    with pytest.raises(ValueError):
        OrderIntent("BTC/USDT", Side.BUY, Decimal("0"))
    with pytest.raises(ValueError):
        OrderIntent("BTC/USDT", Side.BUY, Decimal("1"), OrderType.LIMIT, price=None)
