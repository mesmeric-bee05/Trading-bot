"""Backtest engine and statistics."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from breezy_bot.backtest import (
    BacktestConfig, bootstrap_trade_pnls, compute_metrics, deflated_sharpe_ratio,
    max_drawdown, probabilistic_sharpe_ratio, probability_of_backtest_overfitting,
    run_backtest, series_metrics,
)
from breezy_bot.config import RiskPolicy
from breezy_bot.core import (
    Candle, Fill, OrderIntent, OrderType, Side, Strategy, StrategyState, ZERO, dec,
)
from breezy_bot.marketdata import synthetic_candles


def make_candles(prices, symbol="BTC/USDT"):
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    out = []
    prev = Decimal(str(prices[0]))
    for i, p in enumerate(prices):
        p = Decimal(str(p))
        o = prev
        h = max(o, p) + Decimal("0.5")
        lo = min(o, p) - Decimal("0.5")
        out.append(Candle(symbol, t0 + timedelta(hours=i), o, h, lo, p, Decimal("100")))
        prev = p
    return out


class OneShotStrategy(Strategy):
    name = "one_shot"

    def __init__(self, params=None):
        super().__init__(params)
        self.at_bar = int(self._P("at_bar", 3))
        self.side = self._P("side", "BUY")
        self.qty = Decimal(str(self._P("qty", "0.1")))
        self.price = self._P("price", None)
        self.i = -1
        self.sent = False

    def on_bar(self, candle, state):
        self.i += 1
        if self.i == self.at_bar and not self.sent:
            self.sent = True
            ot = OrderType.LIMIT if self.price is not None else OrderType.MARKET
            return [OrderIntent(candle.symbol, Side(self.side), self.qty, ot,
                                price=Decimal(str(self.price)) if self.price is not None else None,
                                strategy_id=self.name)]
        return []


def test_buy_and_hold_profits_on_rising_series():
    from breezy_bot.strategy import BuyAndHoldStrategy
    candles = make_candles([100 + 2 * i for i in range(50)])
    res = run_backtest(BuyAndHoldStrategy(), candles, BacktestConfig())
    assert res.metrics["total_return"] > 0.5
    assert len(res.fills) == 1
    assert res.fills[0].side == Side.BUY


def test_market_order_fills_at_next_open():
    candles = make_candles([100 + i for i in range(10)])
    cfg = BacktestConfig(maker_fee_bps=ZERO, taker_fee_bps=ZERO, half_spread_bps=ZERO,
                         slippage_bps=ZERO)
    res = run_backtest(OneShotStrategy({"at_bar": 3, "qty": "0.1"}), candles, cfg)
    assert len(res.fills) == 1
    fill = res.fills[0]
    assert fill.ts == candles[4].ts          # next bar's timestamp
    assert fill.price == candles[4].open     # next bar's open, zero costs
    assert fill.liquidity == "taker"


def test_no_lookahead_last_bar_intent_never_fills():
    candles = make_candles([100 + i for i in range(10)])
    res = run_backtest(OneShotStrategy({"at_bar": 9, "qty": "0.1"}), candles,
                       BacktestConfig())
    assert res.fills == []
    assert any("last bar" in w for w in res.warnings)


def test_costs_reduce_returns():
    from breezy_bot.strategy import VolatilityTargetedTrendStrategy
    candles = synthetic_candles(n=700, seed=11)
    free = run_backtest(VolatilityTargetedTrendStrategy(),
                        candles, BacktestConfig(maker_fee_bps=ZERO, taker_fee_bps=ZERO,
                                                half_spread_bps=ZERO, slippage_bps=ZERO))
    costly = run_backtest(VolatilityTargetedTrendStrategy(), candles,
                          BacktestConfig(maker_fee_bps=dec("50"), taker_fee_bps=dec("50"),
                                         half_spread_bps=dec("25"), slippage_bps=dec("10")))
    assert len(free.fills) > 0
    assert costly.metrics["total_return"] < free.metrics["total_return"]
    assert costly.metrics["total_fees"] > 0


def test_limit_order_maker_fill_and_expiry():
    # Bar 3 low touches 98 (limit buy 98.5), maker fee applies.
    candles = make_candles([100, 100, 100, 99, 101, 102, 103])
    candles[2] = Candle("BTC/USDT", candles[2].ts, Decimal("100"), Decimal("100.5"),
                        Decimal("99.5"), Decimal("100"), Decimal("100"))
    cfg = BacktestConfig(maker_fee_bps=dec("1"), taker_fee_bps=dec("10"),
                         half_spread_bps=ZERO, slippage_bps=ZERO)
    res = run_backtest(OneShotStrategy({"at_bar": 2, "qty": "0.1", "price": "99.2"}),
                       candles, cfg)
    assert len(res.fills) == 1
    f = res.fills[0]
    assert f.liquidity == "maker" and f.price == Decimal("99.2")
    assert f.ts == candles[3].ts

    # A limit never touched is canceled after one bar.
    res2 = run_backtest(OneShotStrategy({"at_bar": 2, "qty": "0.1", "price": "50"}),
                        candles, cfg)
    assert res2.fills == []
    assert any(r["reason"] == "LIMIT_NOT_FILLED" for r in res2.rejected)


def test_sell_without_position_rejected():
    res = run_backtest(OneShotStrategy({"at_bar": 1, "side": "SELL", "qty": "0.1"}),
                       make_candles([100 + i for i in range(8)]), BacktestConfig())
    assert res.fills == []
    assert any(r["reason"] == "NO_POSITION" for r in res.rejected)


def test_buy_is_shrunk_to_available_cash():
    res = run_backtest(OneShotStrategy({"at_bar": 1, "qty": "100"}),
                       make_candles([100 + i for i in range(8)]),
                       BacktestConfig(starting_cash=Decimal("500")))
    assert len(res.fills) == 1
    assert res.fills[0].qty * res.fills[0].price <= Decimal("500")


def test_risk_policy_enforced_in_backtest():
    policy = RiskPolicy(max_order_notional=Decimal("1000"), max_position_notional_per_symbol=Decimal("1000"),
                        max_gross_exposure=Decimal("1000"), max_position_pct_equity=Decimal("100"),
                        min_order_notional=Decimal("1"))
    cfg = BacktestConfig(risk_policy=policy)
    # 2 units * 100 = 200 > 1000? no; use 20 units -> 2000 > 1000
    res = run_backtest(OneShotStrategy({"at_bar": 1, "qty": "20"}),
                       make_candles([100 + i for i in range(8)]), cfg)
    assert res.fills == []
    assert any(r["reason"] == "MAX_ORDER_NOTIONAL" for r in res.rejected)


def test_metrics_basic_shape():
    candles = synthetic_candles(n=300, seed=2)
    from breezy_bot.strategy import MeanReversionStrategy
    res = run_backtest(MeanReversionStrategy(), candles, BacktestConfig())
    for key in ("sharpe", "sortino", "calmar", "max_drawdown", "total_return", "total_trades",
                "var_99", "cvar_99", "ending_equity"):
        assert key in res.metrics
    assert res.metrics["ending_equity"] == pytest.approx(float(res.equity_curve[-1][1]))


def test_max_drawdown_known_series():
    dd, dur = max_drawdown([1.0, 1.2, 0.9, 1.0, 1.3])
    assert dd == pytest.approx(0.25)
    assert dur == 2


def test_series_metrics_zero_vol_guard():
    m = series_metrics([0.0] * 10, 365)
    assert m["sharpe"] == 0.0 and m["total_return"] == 0.0


def test_trade_stats():
    m = series_metrics([0.01, -0.005, 0.02], 365, trade_pnls=[10, -5, 20])
    assert m["total_trades"] == 3
    assert m["win_rate"] == pytest.approx(2 / 3)
    assert m["profit_factor"] == pytest.approx(30 / 5)


# -- overfitting statistics -----------------------------------------------
def test_psr_high_for_strong_positive_series_and_low_for_negative():
    good = [0.01 + 0.001 * ((i % 3) - 1) for i in range(60)]
    bad = [-0.01 + 0.001 * ((i % 3) - 1) for i in range(60)]
    assert probabilistic_sharpe_ratio(good) > 0.99
    assert probabilistic_sharpe_ratio(bad) < 0.01
    assert probabilistic_sharpe_ratio(good[:2]) == 0.0


def test_dsr_is_not_greater_than_psr_and_bounded():
    rets = [0.004 + 0.002 * ((i % 5) - 2) / 2 for i in range(120)]
    trials = [0.02, 0.05, 0.10, 0.15, 0.30]
    info = deflated_sharpe_ratio(rets, trial_sharpes=trials)
    assert 0.0 <= info["dsr"] <= 1.0
    assert info["dsr"] <= info["psr"] + 1e-12
    assert info["n_trials"] == 5.0


def test_pbo_zero_when_one_strategy_dominates():
    n = 4
    t = 80
    dominant = [0.02 + 0.0001 * (i % 3) for i in range(t)]
    others = [[0.0001 * ((i + j) % 5) - 0.0002 for i in range(t)] for j in range(n - 1)]
    info = probability_of_backtest_overfitting([dominant] + others, n_splits=8)
    assert info["pbo"] == 0.0
    assert info["n_combos"] > 0


def test_pbo_bounds_on_mixed_matrix():
    matrix = [[((i * 7 + j * 13) % 11 - 5) / 1000.0 for i in range(64)] for j in range(4)]
    info = probability_of_backtest_overfitting(matrix, n_splits=8)
    assert 0.0 <= info["pbo"] <= 1.0


def test_pbo_requires_two_strategies():
    info = probability_of_backtest_overfitting([[0.01] * 10])
    assert info["pbo"] is None


def test_bootstrap_trade_pnls():
    info = bootstrap_trade_pnls([10.0] * 20, n_sims=200)
    assert info["median"] == pytest.approx(200.0)
    assert info["prob_loss"] == 0.0
