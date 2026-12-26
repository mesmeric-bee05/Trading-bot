"""Walk-forward validation, sensitivity, trial registry, promotion gate, allocator."""

from types import SimpleNamespace

import pytest

from breezy_bot.backtest.engine import BacktestConfig, BacktestResult, run_backtest
from breezy_bot.backtest.validate import (
    GateThresholds, PromotionGate, TrialRegistry, parameter_sensitivity, walk_forward,
)
from breezy_bot.marketdata import synthetic_candles
from breezy_bot.portfolio import correlation_matrix, inverse_vol_weights, risk_parity_weights
from breezy_bot.strategy import make_strategy


def test_walk_forward_runs_and_reports(candles):
    wf = walk_forward(
        "vol_trend", synthetic_candles(n=900, seed=4),
        [{"fast": 10, "slow": 80}, {"fast": 20, "slow": 100}],
        config=BacktestConfig(), train_bars=300, test_bars=150, purge_bars=10,
    )
    assert wf.windows_tested >= 2
    assert wf.total_trials == 2 * wf.windows_tested
    assert len(wf.oos_returns) > 0
    for key in ("sharpe", "total_return", "max_drawdown"):
        assert key in wf.oos_metrics
    assert 0.0 <= wf.worst_window_drawdown


def test_walk_forward_insufficient_data_raises():
    with pytest.raises(ValueError):
        walk_forward("vol_trend", synthetic_candles(n=100), [{}], train_bars=300,
                     test_bars=150)


def test_parameter_sensitivity(candles):
    info = parameter_sensitivity(
        "vol_trend", candles,
        [{"fast": 16, "slow": 100}, {"fast": 20, "slow": 100}, {"fast": 24, "slow": 100}],
        config=BacktestConfig(),
    )
    assert len(info["trials"]) == 3
    assert 0.0 <= info["degradation"] <= 1.0
    assert 0.0 <= info["stable_fraction"] <= 1.0


def test_trial_registry_roundtrip(tmp_path):
    reg = TrialRegistry(tmp_path / "trials.jsonl")
    assert reg.count() == 0
    reg.record(strategy="s", params={"a": 1}, data_hash="h", sharpe_per_period=0.1,
               metrics={"sharpe": 1.0})
    reg.record(strategy="s", params={"a": 2}, data_hash="h", sharpe_per_period=0.2,
               metrics={"sharpe": 2.0})
    reg.record(strategy="other", params={}, data_hash="h", sharpe_per_period=0.05,
               metrics={"sharpe": 0.5})
    assert reg.count() == 3
    assert reg.trial_sharpes("s") == [0.1, 0.2]
    assert len(reg.trial_sharpes()) == 3


def _fake_wf(total_return=0.2, sharpe=1.0, ratio=0.9, dd=0.05, trades=100):
    return SimpleNamespace(
        oos_metrics={"total_return": total_return, "total_trades": trades},
        oos_sharpe_median=sharpe, oos_to_is_ratio=ratio,
        worst_window_drawdown=dd, windows_tested=3,
    )


def _stressed(total_return=0.1):
    return SimpleNamespace(metrics={"total_return": total_return})


def test_gate_promotes_strong_candidate():
    # Use lenient statistical thresholds because synthetic returns are short.
    gate = PromotionGate(GateThresholds(
        min_oos_sharpe=-10, min_oos_to_is_ratio=-10, max_drawdown_pct=100,
        max_parameter_degradation=1.0, min_psr=0.0, min_dsr=0.0, min_trades=1,
    ))
    returns = [0.001 * (1 if i % 2 == 0 else -0.5) for i in range(50)]
    res = gate.evaluate(wf=_fake_wf(), sensitivity={"degradation": 0.1}, stressed=_stressed(),
                        returns=returns, trade_count=50)
    assert res.passed and res.verdict == "PROMOTE"


def test_gate_rejects_losing_candidate():
    gate = PromotionGate()
    returns = [-0.001] * 50
    res = gate.evaluate(wf=_fake_wf(total_return=-0.2, sharpe=-1, ratio=0.1, dd=0.4),
                        sensitivity={"degradation": 0.9}, stressed=_stressed(-0.3),
                        returns=returns, trade_count=2)
    assert not res.passed and res.verdict == "REJECT"
    blocking = {c.name for c in res.checks if not c.passed}
    assert {"oos_positive_net_return", "oos_sharpe", "worst_window_drawdown_pct",
            "parameter_stability", "stressed_cost_return", "min_trades"} <= blocking


def test_allocator_inverse_vol():
    w = inverse_vol_weights({"a": 0.1, "b": 0.2, "c": 0.4}, max_weight=0.5, min_weight=0.0)
    assert sum(w.values()) == pytest.approx(1.0)
    assert max(w.values()) <= 0.5 + 1e-9
    assert w["a"] > w["b"] > w["c"]


def test_allocator_capacity_penalty():
    base = inverse_vol_weights({"a": 0.2, "b": 0.2}, max_weight=0.9, min_weight=0.0)
    pen = inverse_vol_weights({"a": 0.2, "b": 0.2}, max_weight=0.9, min_weight=0.0,
                              capacity_penalty={"a": 1.0})
    assert base["a"] == pytest.approx(base["b"])
    assert pen["a"] < pen["b"]


def test_allocator_risk_parity_and_correlation():
    a = [0.01, -0.005, 0.02, 0.001, -0.002, 0.003]
    b = [0.002, 0.001, -0.001, 0.002, 0.001, -0.001]
    w = risk_parity_weights({"a": a, "b": b}, max_weight=0.8, min_weight=0.0)
    assert sum(w.values()) == pytest.approx(1.0)
    cm = correlation_matrix({"a": a, "b": b})
    assert cm["a"]["a"] == pytest.approx(1.0)
    assert cm["a"]["b"] == pytest.approx(cm["b"]["a"])
