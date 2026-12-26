"""Command line interface: backtest, validate, paper, serve.

Examples:
    breezy backtest --strategy vol_trend --bars 2000
    breezy validate --strategy mean_reversion --bars 2400
    breezy paper --strategy vol_trend --bars 600
    breezy serve --host 127.0.0.1 --port 8000
"""

from __future__ import annotations

import argparse
import json
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any, Optional

from .backtest.engine import BacktestConfig, run_backtest
from .backtest.stats import deflated_sharpe_ratio, probabilistic_sharpe_ratio
from .backtest.validate import (
    GateThresholds, PromotionGate, TrialRegistry, parameter_sensitivity, walk_forward,
)
from .config import RiskPolicy, load_risk_policy
from .core import Strategy
from .marketdata import (
    check_candle_quality, load_candles_csv, synthetic_candles,
)
from .runtime import PaperTradingEngine
from .strategy import STRATEGIES, make_strategy

DISCLAIMER = (
    "Simulation only. A backtest is a historical hypothesis test, not a forecast or a promise "
    "of profit. Nothing here is investment advice."
)

PARAM_GRIDS: dict[str, list[dict[str, Any]]] = {
    "vol_trend": [
        {"fast": f, "slow": s} for f in (10, 20, 30) for s in (80, 100, 130)
    ],
    "mean_reversion": [
        {"lookback": lb, "entry_z": z} for lb in (20, 30, 40) for z in (1.5, 2.0, 2.5)
    ],
    "avellaneda_stoikov": [
        {"gamma": g, "kappa": k} for g in (0.05, 0.1, 0.2) for k in (1.0, 1.5, 2.0)
    ],
    "buy_and_hold": [{"allocation": a} for a in ("0.5", "0.75", "0.98")],
}

SENSITIVITY_GRIDS: dict[str, list[dict[str, Any]]] = {
    "vol_trend": [{"fast": f, "slow": s} for f in (16, 20, 24) for s in (80, 100, 125)],
    "mean_reversion": [{"lookback": lb, "entry_z": z} for lb in (24, 30, 36)
                       for z in (1.6, 2.0, 2.4)],
    "avellaneda_stoikov": [{"gamma": g, "kappa": k} for g in (0.08, 0.1, 0.12)
                           for k in (1.2, 1.5, 1.8)],
    "buy_and_hold": [{"allocation": a} for a in ("0.7", "0.85", "0.98")],
}


def _fmt(v: Any) -> str:
    if isinstance(v, float):
        if v != v:
            return "nan"
        if v == float("inf"):
            return "inf"
        return f"{v:.4f}"
    return str(v)


def _print_metrics(title: str, m: dict[str, Any], keys: list[str]) -> None:
    print(f"\n{title}")
    print("-" * len(title))
    for k in keys:
        if k in m:
            print(f"  {k:28s} {_fmt(m[k])}")


def _load_data(args) -> list:
    if getattr(args, "csv", None):
        candles = load_candles_csv(args.csv, symbol=args.symbol)
    else:
        candles = synthetic_candles(
            symbol=args.symbol, n=args.bars, seed=args.seed,
            interval=_interval(args.interval),
        )
    rep = check_candle_quality(candles)
    if not rep.ok:
        print(f"data quality warnings: {rep.issues[:5]}", file=sys.stderr)
    return candles


def _interval(name: str):
    from datetime import timedelta
    return {"1h": timedelta(hours=1), "15m": timedelta(minutes=15),
            "5m": timedelta(minutes=5), "1d": timedelta(days=1)}.get(name, timedelta(hours=1))


def _config(args, policy: Optional[RiskPolicy]) -> BacktestConfig:
    ppy = {"1h": 8760.0, "15m": 35040.0, "5m": 105120.0, "1d": 365.0}.get(
        getattr(args, "interval", "1h"), 8760.0
    )
    return BacktestConfig(starting_cash=Decimal(str(args.starting_cash)),
                          periods_per_year=ppy, risk_policy=policy)


def cmd_backtest(args) -> int:
    candles = _load_data(args)
    params = json.loads(args.params) if args.params else {}
    policy = load_risk_policy(args.risk_policy)
    config = _config(args, policy)
    strat = make_strategy(args.strategy, params)
    res = run_backtest(strat, candles, config)
    keys = ["total_return", "annualized_return", "sharpe", "sortino", "calmar",
            "max_drawdown", "max_drawdown_duration", "var_99", "cvar_99", "total_trades",
            "win_rate", "profit_factor", "turnover", "exposure_avg_pct", "total_fees",
            "ending_equity"]
    print(DISCLAIMER)
    _print_metrics(f"Backtest: {args.strategy} on {candles[0].symbol} "
                   f"({len(candles)} bars, {getattr(args, 'csv', None) or 'synthetic data'})",
                   res.metrics, keys)
    if res.rejected:
        print(f"\n  risk/cost rejections: {len(res.rejected)} (first: {res.rejected[0]})")
    for w in res.warnings:
        print(f"  warning: {w}")
    if args.json:
        Path(args.json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json).write_text(json.dumps(res.to_dict(), indent=2, default=str))
        print(f"\nreport written to {args.json}")
    return 0


def cmd_validate(args) -> int:
    from datetime import timedelta
    candles = _load_data(args)
    policy = load_risk_policy(args.risk_policy)
    config = _config(args, policy)
    grid = PARAM_GRIDS.get(args.strategy)
    if grid is None:
        print(f"no parameter grid defined for {args.strategy}", file=sys.stderr)
        return 2
    try:
        wf = walk_forward(
            args.strategy, candles, grid, config=config,
            train_bars=args.train, test_bars=args.test, purge_bars=args.purge,
        )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    sens = parameter_sensitivity(args.strategy, candles, SENSITIVITY_GRIDS[args.strategy],
                                 config=config)
    best_window_params = max(wf.windows, key=lambda w: w.is_sharpe).params
    stressed = run_backtest(make_strategy(args.strategy, best_window_params), candles,
                            config.stressed_costs())
    registry = TrialRegistry(Path(args.data_dir) / "trials.jsonl")
    for w in wf.windows:
        per_period = float(w.oos_metrics["sharpe"]) / (config.periods_per_year ** 0.5)
        registry.record(strategy=args.strategy, params=w.params, data_hash="synthetic",
                        sharpe_per_period=per_period, metrics={
                            "oos_sharpe": w.oos_metrics["sharpe"],
                            "oos_return": w.oos_metrics["total_return"],
                        }, tag="walk_forward")
    trial_sharpes = registry.trial_sharpes(args.strategy)
    gate = PromotionGate(GateThresholds(
        min_trades=args.min_trades if args.min_trades is not None else 20,
    ))
    result = gate.evaluate(
        wf=wf, sensitivity=sens, stressed=stressed,
        returns=wf.oos_returns, trade_count=int(wf.oos_metrics.get("total_trades", 0)),
        trial_sharpes=trial_sharpes,
    )
    print(DISCLAIMER)
    print(f"\nWalk-forward: {wf.windows_tested} windows, {wf.total_trials} in-sample trials")
    print(f"  IS median Sharpe   {wf.is_sharpe_median:.4f}")
    print(f"  OOS median Sharpe  {wf.oos_sharpe_median:.4f}")
    print(f"  OOS/IS ratio       {wf.oos_to_is_ratio:.4f}")
    print(f"  OOS total return   {float(wf.oos_metrics['total_return']):.4f}")
    print(f"  worst window DD    {wf.worst_window_drawdown * 100:.2f}%")
    print(f"Parameter sensitivity: degradation={sens['degradation']:.4f}, "
          f"stable={sens['stable_fraction']:.2f}")
    print(f"Stressed (2x costs) total return: {float(stressed.metrics['total_return']):.4f}")
    dsr = deflated_sharpe_ratio(wf.oos_returns, trial_sharpes=trial_sharpes)
    print(f"PSR={probabilistic_sharpe_ratio(wf.oos_returns):.4f}  "
          f"DSR={dsr['dsr']:.4f} over {dsr['n_trials']:.0f} trials")
    print("\nPromotion gate:")
    for c in result.checks:
        mark = "PASS" if c.passed else "FAIL"
        print(f"  [{mark}] {c.name:28s} value={_fmt(c.value)} threshold={_fmt(c.threshold)}")
    print(f"\nVerdict: {result.verdict}")
    if args.json:
        Path(args.json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json).write_text(json.dumps({
            "verdict": result.verdict, "gate": result.to_dict(),
            "walk_forward": {
                "windows": wf.windows_tested, "trials": wf.total_trials,
                "is_sharpe_median": wf.is_sharpe_median,
                "oos_sharpe_median": wf.oos_sharpe_median,
                "oos_to_is_ratio": wf.oos_to_is_ratio,
                "worst_window_drawdown": wf.worst_window_drawdown,
                "oos_metrics": wf.oos_metrics,
            },
            "sensitivity": {"degradation": sens["degradation"],
                            "stable_fraction": sens["stable_fraction"]},
            "dsr": dsr,
        }, indent=2, default=str))
    return 0 if result.passed else 1


def cmd_paper(args) -> int:
    candles = _load_data(args)
    policy = load_risk_policy(args.risk_policy)
    strat = make_strategy(args.strategy, json.loads(args.params) if args.params else {})
    audit_dir = Path(args.data_dir) / "audit"
    from .security.audit import AuditLog
    audit = AuditLog(audit_dir / "paper_audit.jsonl")
    engine = PaperTradingEngine(strat, policy, starting_cash=Decimal(str(args.starting_cash)),
                                audit=audit)
    result = engine.run(candles)
    eq = engine.account.equity()
    print(DISCLAIMER)
    print(f"\nPaper trading: {args.strategy} over {len(candles)} bars")
    print(f"  fills                {len(result.fills)}")
    print(f"  rejected intents     {len(result.rejected)}")
    print(f"  starting cash        {args.starting_cash}")
    print(f"  ending equity        {eq:.2f}")
    print(f"  realised P&L         {engine.account.realized_pnl:.2f}")
    print(f"  fees paid            {engine.account.fees_paid:.2f}")
    print(f"  positions            {engine.account.positions}")
    if result.reconciliation:
        print(f"  reconciliation       {'OK' if result.reconciliation.ok else 'DRIFT: ' + result.reconciliation.message}")
    ok, bad = audit.verify()
    print(f"  audit chain          {'OK' if ok else 'BROKEN at ' + str(bad)} ({audit.length} entries)")
    return 0


def cmd_serve(args) -> int:
    import uvicorn
    uvicorn.run("breezy_bot.api.app:create_app", factory=True, host=args.host, port=args.port)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="breezy", description="Breezy Trading Bot CLI (paper first)")
    sub = p.add_subparsers(dest="command", required=True)

    def common(sp, data: bool = True):
        sp.add_argument("--strategy", default="vol_trend", choices=sorted(STRATEGIES))
        sp.add_argument("--params", default="", help="JSON object of strategy params")
        sp.add_argument("--risk-policy", default=None)
        sp.add_argument("--starting-cash", default="10000")
        sp.add_argument("--data-dir", default="data")
        if data:
            sp.add_argument("--csv", default=None, help="OHLCV CSV file (default: synthetic)")
            sp.add_argument("--symbol", default="BTC/USDT")
            sp.add_argument("--bars", type=int, default=1500)
            sp.add_argument("--seed", type=int, default=42)
            sp.add_argument("--interval", default="1h", choices=["5m", "15m", "1h", "1d"])

    b = sub.add_parser("backtest", help="run one historical simulation")
    common(b)
    b.add_argument("--json", default=None)
    b.set_defaults(func=cmd_backtest)

    v = sub.add_parser("validate", help="walk-forward, sensitivity, stressed costs, promotion gate")
    common(v)
    v.add_argument("--train", type=int, default=500)
    v.add_argument("--test", type=int, default=250)
    v.add_argument("--purge", type=int, default=24)
    v.add_argument("--min-trades", type=int, default=None)
    v.add_argument("--json", default=None)
    v.set_defaults(func=cmd_validate)

    pa = sub.add_parser("paper", help="run the paper-trading engine on a candle stream")
    common(pa)
    pa.set_defaults(func=cmd_paper)

    s = sub.add_parser("serve", help="start the API control plane")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8000)
    s.set_defaults(func=cmd_serve)
    return p


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
