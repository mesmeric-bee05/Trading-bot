"""Validation protocol: walk-forward, parameter sensitivity, trial registry, promotion gate.

Nothing here proves future profit. It is a documented filter that rejects
fragile or overfit strategies before capital is risked.
"""

from __future__ import annotations

import json
import statistics
import threading
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from ..core import Candle, ZERO, canonical_json, sha256_hex, utcnow
from ..marketdata import data_fingerprint
from ..strategy import make_strategy
from .engine import BacktestConfig, BacktestResult, run_backtest
from .metrics import series_metrics
from .stats import deflated_sharpe_ratio, probabilistic_sharpe_ratio


# --------------------------------------------------------------------------
# Walk-forward analysis
# --------------------------------------------------------------------------
@dataclass
class WindowResult:
    train_start: datetime
    test_start: datetime
    test_end: datetime
    params: dict[str, Any]
    is_sharpe: float
    oos_metrics: dict[str, Any]
    oos_returns: list[float]


@dataclass
class WalkForwardReport:
    windows: list[WindowResult]
    oos_metrics: dict[str, Any]
    oos_returns: list[float]
    is_sharpe_median: float
    oos_sharpe_median: float
    oos_to_is_ratio: float
    worst_window_drawdown: float
    total_trials: int
    windows_tested: int


def walk_forward(
    strategy_name: str,
    candles: list[Candle],
    param_grid: list[dict[str, Any]],
    base_params: Optional[dict[str, Any]] = None,
    *,
    config: Optional[BacktestConfig] = None,
    train_bars: int = 500,
    test_bars: int = 250,
    purge_bars: int = 1,
) -> WalkForwardReport:
    """Rolling walk-forward: pick the best params on train, apply untouched to test."""
    config = config or BacktestConfig()
    base = dict(base_params or {})
    grid = param_grid or [{}]
    n = len(candles)
    if train_bars + purge_bars + test_bars > n:
        raise ValueError(
            f"need at least {train_bars + purge_bars + test_bars} candles for walk-forward; got {n}"
        )
    windows: list[WindowResult] = []
    oos_returns: list[float] = []
    oos_trade_pnls: list[float] = []
    i = 0
    trials = 0
    while i + train_bars + purge_bars + test_bars <= n:
        train = candles[i:i + train_bars]
        test_start = i + train_bars + purge_bars
        test = candles[test_start:test_start + test_bars]
        best_score = None
        best_params: dict[str, Any] = {}
        for p in grid:
            merged = {**base, **p}
            res = run_backtest(make_strategy(strategy_name, merged), train, config)
            trials += 1
            score = float(res.metrics["sharpe"])
            if best_score is None or score > best_score:
                best_score = score
                best_params = merged
        test_res = run_backtest(make_strategy(strategy_name, best_params), test, config)
        windows.append(WindowResult(
            train_start=train[0].ts, test_start=test[0].ts, test_end=test[-1].ts,
            params=best_params, is_sharpe=float(best_score or 0.0),
            oos_metrics=test_res.metrics, oos_returns=list(test_res.returns),
        ))
        oos_returns.extend(test_res.returns)
        oos_trade_pnls.extend(float(p) for p in test_res.trade_pnls)
        i += test_bars

    if not windows:
        raise ValueError("no complete walk-forward window fits the data")
    oos_metrics = series_metrics(oos_returns, config.periods_per_year,
                                 trade_pnls=oos_trade_pnls)
    oos_metrics["total_trades"] = len(oos_trade_pnls)
    oos_metrics["win_rate"] = (
        sum(1 for p in oos_trade_pnls if p > 0) / len(oos_trade_pnls) if oos_trade_pnls else 0.0
    )
    is_med = statistics.median(w.is_sharpe for w in windows)
    oos_med = statistics.median(float(w.oos_metrics["sharpe"]) for w in windows)
    ratio = (oos_med / is_med) if is_med > 1e-12 else 0.0
    worst_dd = max(float(w.oos_metrics["max_drawdown"]) for w in windows)
    return WalkForwardReport(
        windows=windows, oos_metrics=oos_metrics, oos_returns=oos_returns,
        is_sharpe_median=is_med, oos_sharpe_median=oos_med, oos_to_is_ratio=ratio,
        worst_window_drawdown=worst_dd, total_trials=trials, windows_tested=len(windows),
    )


# --------------------------------------------------------------------------
# Parameter sensitivity
# --------------------------------------------------------------------------
def parameter_sensitivity(
    strategy_name: str,
    candles: list[Candle],
    param_grid: list[dict[str, Any]],
    base_params: Optional[dict[str, Any]] = None,
    *,
    config: Optional[BacktestConfig] = None,
) -> dict[str, Any]:
    """Run neighbouring parameter sets. A strategy that only works at one point is fragile."""
    if not param_grid:
        raise ValueError("empty parameter grid")
    config = config or BacktestConfig()
    base = dict(base_params or {})
    rows = []
    for p in param_grid:
        merged = {**base, **p}
        res = run_backtest(make_strategy(strategy_name, merged), candles, config)
        rows.append({"params": merged, "sharpe": float(res.metrics["sharpe"]),
                     "total_return": float(res.metrics["total_return"]),
                     "max_drawdown": float(res.metrics["max_drawdown"])})
    sharpes = [r["sharpe"] for r in rows]
    best = max(sharpes)
    others = sorted(sharpes)[:-1] if len(sharpes) > 1 else sharpes
    median_other = statistics.median(others) if others else best
    if best > 1e-12:
        degradation = max(0.0, 1.0 - median_other / best)
        stable_fraction = sum(1 for s in sharpes if s >= 0.7 * best) / len(sharpes)
    else:
        degradation = 1.0
        stable_fraction = 0.0
    return {
        "trials": rows, "best_sharpe": best, "median_other_sharpe": median_other,
        "degradation": degradation, "stable_fraction": stable_fraction,
    }


# --------------------------------------------------------------------------
# Trial registry (every trial is logged, not just the winner)
# --------------------------------------------------------------------------
_REGISTRY_LOCK = threading.Lock()


class TrialRegistry:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def record(self, *, strategy: str, params: dict[str, Any], data_hash: str,
               sharpe_per_period: float, metrics: dict[str, Any], tag: str = "") -> dict[str, Any]:
        entry = {
            "id": sha256_hex(canonical_json([strategy, params, data_hash, len(self.all())]))[:16],
            "ts": utcnow().isoformat(),
            "strategy": strategy, "params": params, "data_hash": data_hash,
            "sharpe_per_period": sharpe_per_period, "metrics": metrics, "tag": tag,
        }
        with _REGISTRY_LOCK:
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(canonical_json(entry) + "\n")
        return entry

    def all(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        out = []
        with self.path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    out.append(json.loads(line))
        return out

    def count(self) -> int:
        return len(self.all())

    def trial_sharpes(self, strategy: Optional[str] = None,
                      data_hash: Optional[str] = None) -> list[float]:
        return [float(e["sharpe_per_period"]) for e in self.all()
                if (strategy is None or e["strategy"] == strategy)
                and (data_hash is None or e.get("data_hash") == data_hash)]


# --------------------------------------------------------------------------
# Promotion gate
# --------------------------------------------------------------------------
@dataclass
class GateThresholds:
    min_oos_sharpe: float = 0.5
    min_oos_to_is_ratio: float = 0.7
    max_drawdown_pct: float = 15.0
    max_parameter_degradation: float = 0.30
    min_psr: float = 0.95
    min_dsr: float = 0.90
    min_trades: int = 20
    require_positive_stressed_return: bool = True


@dataclass
class GateCheck:
    name: str
    passed: bool
    value: Any
    threshold: Any
    detail: str = ""


@dataclass
class GateResult:
    passed: bool
    verdict: str
    checks: list[GateCheck] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed, "verdict": self.verdict,
            "checks": [c.__dict__ for c in self.checks],
            "blocking": [c.name for c in self.checks if not c.passed],
        }


class PromotionGate:
    """Paper/deployment gate. Defaults follow the blueprint's proposed thresholds."""

    def __init__(self, thresholds: Optional[GateThresholds] = None) -> None:
        self.t = thresholds or GateThresholds()

    def evaluate(
        self,
        *,
        wf: WalkForwardReport,
        sensitivity: dict[str, Any],
        stressed: BacktestResult,
        returns: list[float],
        trade_count: int,
        trial_sharpes: Optional[list[float]] = None,
        n_trials: Optional[int] = None,
    ) -> GateResult:
        t = self.t
        checks: list[GateCheck] = []

        def add(name, passed, value, threshold, detail=""):
            checks.append(GateCheck(name, bool(passed), value, threshold, detail))

        oos = wf.oos_metrics
        add("oos_positive_net_return", float(oos["total_return"]) > 0.0,
            round(float(oos["total_return"]), 6), "> 0",
            "out-of-sample return after costs must be positive")
        add("oos_sharpe", wf.oos_sharpe_median >= t.min_oos_sharpe,
            round(wf.oos_sharpe_median, 4), t.min_oos_sharpe)
        add("oos_to_is_ratio", wf.oos_to_is_ratio >= t.min_oos_to_is_ratio,
            round(wf.oos_to_is_ratio, 4), t.min_oos_to_is_ratio,
            "OOS median Sharpe must hold at least 70% of IS median")
        add("worst_window_drawdown_pct", wf.worst_window_drawdown * 100 <= t.max_drawdown_pct,
            round(wf.worst_window_drawdown * 100, 2), t.max_drawdown_pct)
        add("parameter_stability", sensitivity["degradation"] <= t.max_parameter_degradation,
            round(sensitivity["degradation"], 4), t.max_parameter_degradation,
            "median neighbouring-parameter degradation")
        add("stressed_cost_return", float(stressed.metrics["total_return"]) > 0.0,
            round(float(stressed.metrics["total_return"]), 6), "> 0",
            "return with doubled fees, spread and slippage")
        psr = probabilistic_sharpe_ratio(returns)
        dsr_info = deflated_sharpe_ratio(returns, trial_sharpes=trial_sharpes, n_trials=n_trials)
        add("psr", psr >= t.min_psr, round(psr, 4), t.min_psr)
        add("deflated_sharpe", dsr_info["dsr"] >= t.min_dsr, round(dsr_info["dsr"], 4),
            t.min_dsr, f"trials={dsr_info['n_trials']:.0f}, sr0={dsr_info['sr0']:.4f}")
        add("min_trades", trade_count >= t.min_trades, trade_count, t.min_trades)

        passed = all(c.passed for c in checks)
        return GateResult(passed=passed, verdict="PROMOTE" if passed else "REJECT", checks=checks)


# --------------------------------------------------------------------------
# Full validation run (shared by the CLI and the dashboard)
# --------------------------------------------------------------------------
def run_promotion_validation(
    strategy_name: str,
    candles: list[Candle],
    param_grid: list[dict[str, Any]],
    sensitivity_grid: list[dict[str, Any]],
    *,
    config: Optional[BacktestConfig] = None,
    train_bars: int = 500,
    test_bars: int = 250,
    purge_bars: int = 24,
    min_trades: Optional[int] = None,
    registry: Optional[TrialRegistry] = None,
    registry_tag: str = "walk_forward",
) -> dict[str, Any]:
    """Walk-forward, sensitivity, stressed costs, PSR/DSR and the promotion gate.

    The deflated Sharpe uses the trials of this run only, so a later run on a
    different data set cannot change this result.
    """
    config = config or BacktestConfig()
    grid = param_grid or [{}]
    wf = walk_forward(
        strategy_name, candles, grid, config=config,
        train_bars=train_bars, test_bars=test_bars, purge_bars=purge_bars,
    )
    sens = parameter_sensitivity(strategy_name, candles, sensitivity_grid, config=config)
    best_window_params = max(wf.windows, key=lambda w: w.is_sharpe).params
    stressed = run_backtest(make_strategy(strategy_name, best_window_params), candles,
                            config.stressed_costs())
    fingerprint = data_fingerprint(candles)
    if registry is not None:
        for w in wf.windows:
            per_period = float(w.oos_metrics["sharpe"]) / (config.periods_per_year ** 0.5)
            registry.record(strategy=strategy_name, params=w.params,
                            data_hash=fingerprint, sharpe_per_period=per_period,
                            metrics={
                                "oos_sharpe": w.oos_metrics["sharpe"],
                                "oos_return": w.oos_metrics["total_return"],
                            }, tag=registry_tag)
    trial_sharpes = [
        float(w.oos_metrics["sharpe"]) / (config.periods_per_year ** 0.5)
        for w in wf.windows
    ]
    gate = PromotionGate(GateThresholds(
        min_trades=min_trades if min_trades is not None else 20,
    ))
    result = gate.evaluate(
        wf=wf, sensitivity=sens, stressed=stressed,
        returns=wf.oos_returns, trade_count=int(wf.oos_metrics.get("total_trades", 0)),
        trial_sharpes=trial_sharpes,
    )
    psr = probabilistic_sharpe_ratio(wf.oos_returns)
    dsr = deflated_sharpe_ratio(wf.oos_returns, trial_sharpes=trial_sharpes)
    return {
        "strategy": strategy_name, "fingerprint": fingerprint,
        "walk_forward": wf, "sensitivity": sens, "stressed": stressed,
        "gate": result, "verdict": result.verdict, "passed": result.passed,
        "psr": psr, "dsr": dsr, "trial_sharpes": trial_sharpes,
        "train_bars": train_bars, "test_bars": test_bars, "purge_bars": purge_bars,
    }
