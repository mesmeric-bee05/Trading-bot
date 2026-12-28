"""Command line interface: backtest, validate, paper, serve.

Examples:
    breezy backtest --strategy vol_trend --bars 2000
    breezy validate --strategy mean_reversion --bars 2400
    breezy assistant --question "What does Sharpe mean?"
    breezy paper --strategy vol_trend --bars 600
    breezy serve --host 127.0.0.1 --port 8000
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any, Optional

from .backtest.engine import BacktestConfig, run_backtest
from .backtest.validate import (
    TrialRegistry, run_promotion_validation,
)
from .config import RiskPolicy, load_risk_policy
from .core import Strategy
from .marketdata import (
    check_candle_quality, candles_to_csv, data_fingerprint, load_candles_csv,
    synthetic_candles,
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
    "regime_trend": [
        {"fast": f, "slow": s} for f in (8, 10, 12) for s in (40, 50, 60)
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
    "regime_trend": [{"fast": f, "slow": s} for f in (9, 10, 11) for s in (45, 50, 55)],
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
        source = args.csv
    elif getattr(args, "source", "synthetic") == "live":
        from .marketdata_live import fetch_ohlcv_candles
        venue = getattr(args, "market_venue", "okx")
        candles = fetch_ohlcv_candles(
            symbol=args.symbol, timeframe=args.interval, bars=args.bars, venue=venue,
        )
        source = f"{venue} public data"
        print(f"data: {len(candles)} {args.interval} candles for {args.symbol} "
              f"from {venue} (public market data)", file=sys.stderr)
    else:
        candles = synthetic_candles(
            symbol=args.symbol, n=args.bars, seed=args.seed,
            interval=_interval(args.interval),
        )
        source = "synthetic data"
    rep = check_candle_quality(candles)
    if not rep.ok:
        print(f"data quality warnings: {rep.issues[:5]}", file=sys.stderr)
    _load_data.last_source = source  # type: ignore[attr-defined]
    return candles


def validate_window_defaults(interval: str) -> tuple[int, int, int]:
    """Default walk-forward train, test and purge bars for the bar size.

    Daily bars have far fewer observations than hourly bars. A 600-bar train
    (about 20 months) and a 300-bar test (about 10 months) give each unseen
    window enough trades and enough bars to measure.
    """
    if interval == "1d":
        return 600, 300, 24
    return 500, 250, 24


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
    source = getattr(_load_data, "last_source", "synthetic data")
    print(f"\nData: {candles[0].symbol} {args.interval} from {candles[0].ts.isoformat()} "
          f"to {candles[-1].ts.isoformat()} (hash {res.data_hash[:12]})")
    _print_metrics(f"Backtest: {args.strategy} on {candles[0].symbol} "
                   f"({len(candles)} bars, {source})",
                   res.metrics, keys)
    if res.rejected:
        print(f"\n  risk/cost rejections: {len(res.rejected)} (first: {res.rejected[0]})")
        reasons = {str(r.get("reason")) for r in res.rejected if isinstance(r, dict)}
        if any("SYMBOL_NOT_ALLOWED" in r for r in reasons):
            print("  hint: this symbol is not in allowed_symbols in the risk policy file "
                  "(default configs/risk_policy.yaml). The fail-closed risk engine blocked "
                  "every order.")
    for w in res.warnings:
        print(f"  warning: {w}")
    if args.json:
        Path(args.json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json).write_text(json.dumps(res.to_dict(), indent=2, default=str))
        print(f"\nreport written to {args.json}")
    if getattr(args, "report_csv", None):
        from .backtest.report import backtest_report_csv
        report = backtest_report_csv(
            res, strategy=args.strategy, symbol=candles[0].symbol, interval=args.interval,
            bars=len(candles), source=source,
            venue=getattr(args, "market_venue", "") if source != "synthetic data" else "",
        )
        Path(args.report_csv).parent.mkdir(parents=True, exist_ok=True)
        Path(args.report_csv).write_text(report, encoding="utf-8")
        print(f"report CSV written to {args.report_csv}")
    return 0


def cmd_validate(args) -> int:
    candles = _load_data(args)
    policy = load_risk_policy(args.risk_policy)
    config = _config(args, policy)
    grid = PARAM_GRIDS.get(args.strategy)
    if grid is None:
        print(f"no parameter grid defined for {args.strategy}", file=sys.stderr)
        return 2
    d_train, d_test, d_purge = validate_window_defaults(args.interval)
    train_bars = args.train if args.train is not None else d_train
    test_bars = args.test if args.test is not None else d_test
    purge_bars = args.purge if args.purge is not None else d_purge
    registry = TrialRegistry(Path(args.data_dir) / "trials.jsonl")
    try:
        out = run_promotion_validation(
            args.strategy, candles, grid, SENSITIVITY_GRIDS[args.strategy],
            config=config, train_bars=train_bars, test_bars=test_bars,
            purge_bars=purge_bars, min_trades=args.min_trades, registry=registry,
        )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    wf = out["walk_forward"]
    sens = out["sensitivity"]
    stressed = out["stressed"]
    result = out["gate"]
    dsr = out["dsr"]
    print(DISCLAIMER)
    print(f"\nWalk-forward: {wf.windows_tested} windows, {wf.total_trials} in-sample trials "
          f"(train {train_bars}, test {test_bars}, purge {purge_bars} bars)")
    print(f"  IS median Sharpe   {wf.is_sharpe_median:.4f}")
    print(f"  OOS median Sharpe  {wf.oos_sharpe_median:.4f}")
    print(f"  OOS/IS ratio       {wf.oos_to_is_ratio:.4f}")
    print(f"  OOS total return   {float(wf.oos_metrics['total_return']):.4f}")
    print(f"  worst window DD    {wf.worst_window_drawdown * 100:.2f}%")
    print(f"Parameter sensitivity: degradation={sens['degradation']:.4f}, "
          f"stable={sens['stable_fraction']:.2f}")
    print(f"Stressed (2x costs) total return: {float(stressed.metrics['total_return']):.4f}")
    print(f"PSR={out['psr']:.4f}  "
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


def cmd_assistant(args) -> int:
    from .api.assistant import answer_question

    context: dict[str, Any] = {}
    if args.context_json:
        context = json.loads(Path(args.context_json).read_text(encoding="utf-8"))
    reply = answer_question(args.question, context)
    print(f"mode: {reply.get('mode')}")
    print(reply.get("answer", ""))
    if reply.get("error"):
        print(f"provider error: {reply['error']}", file=sys.stderr)
    print(f"\n{reply.get('disclaimer', '')}")
    return 0 if reply.get("mode") in ("builtin", "llm") else 1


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


def cmd_fetch_data(args) -> int:
    from .marketdata_live import fetch_ohlcv_candles

    try:
        candles = fetch_ohlcv_candles(
            symbol=args.symbol, timeframe=args.interval, bars=args.bars, venue=args.venue,
        )
    except Exception as exc:  # noqa: BLE001 - report network/venue failure plainly
        print(f"fetch failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    out = Path(args.out) if args.out else (
        Path(args.data_dir) / "market" /
        f"{args.venue}_{args.symbol.replace('/', '')}_{args.interval}.csv"
    )
    candles_to_csv(candles, out)
    rep = check_candle_quality(candles)
    print(f"venue:       {args.venue} (public market data, no API key)")
    print(f"symbol:      {args.symbol} {args.interval}")
    print(f"candles:     {len(candles)}")
    print(f"first bar:   {candles[0].ts.isoformat()}  close={candles[0].close}")
    print(f"last bar:    {candles[-1].ts.isoformat()}  close={candles[-1].close}")
    print(f"data hash:   {data_fingerprint(candles)[:16]}")
    print(f"quality:     {'OK' if rep.ok else str(len(rep.issues)) + ' issue(s): ' + '; '.join(rep.issues[:3])}")
    print(f"saved:       {out}")
    print(f"\nUse it with:\n  breezy backtest --csv {out} --symbol {args.symbol} --interval {args.interval}")
    return 0


def cmd_verify_adapter(args) -> int:
    from .connectors.verify import verify_adapter

    rep = verify_adapter(
        venue=args.venue, symbol=args.symbol, sandbox=args.sandbox,
        allow_mainnet_orders=args.allow_mainnet_orders,
    )
    print(f"Adapter verification: {rep.venue} ({'sandbox' if rep.sandbox else 'live public'}) {rep.symbol}")
    print("-" * 60)
    for c in rep.checks:
        mark = "PASS" if c.passed else "FAIL"
        print(f"  [{mark}] {c.name:16s} {c.detail}")
    print()
    if rep.ok and not rep.order_cycle_tested:
        print("Result: PUBLIC CHECKS PASSED. Order lifecycle NOT verified "
              "(no testnet keys). Live trading stays off.")
    elif rep.ok:
        print("Result: ALL CHECKS PASSED on testnet.")
    else:
        print("Result: VERIFICATION FAILED.")
    return 0 if rep.ok else 2


def cmd_serve(args) -> int:
    import uvicorn
    print(f"Dashboard: http://{args.host}:{args.port}/")
    uvicorn.run("breezy_bot.api.app:create_app", factory=True, host=args.host, port=args.port)
    return 0


def cmd_create_user(args) -> int:
    from .api.auth import UserAccount, UserStore, new_tenant_id, validate_new_account
    from .security.rbac import Role

    password = args.password
    if not password:
        import getpass
        password = getpass.getpass("Password: ")
    try:
        username, email, pw = validate_new_account(args.username, args.email, password)
        role = Role(args.role)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    tenant = args.tenant or new_tenant_id()
    backend = None
    dsn = os.environ.get("BREEZY_DATABASE_URL", "").strip()
    if dsn:
        from .api.pgstore import PostgresBackend
        try:
            backend = PostgresBackend(dsn)
            backend.init_schema()
        except Exception as exc:  # noqa: BLE001 - report plainly
            print(f"error: database unavailable: {type(exc).__name__}: {exc}",
                  file=sys.stderr)
            return 2
    store = UserStore(Path(args.data_dir) / "users.json", backend=backend)
    try:
        store.add(UserAccount.create(username, tenant, role, pw, email=email))
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"account created: {username} <{email}> role={role.value} tenant={tenant}")
    where = "Supabase Postgres" if backend is not None else str(store.path)
    print(f"saved in {where} (password is stored only as a salted hash)")
    return 0


def cmd_set_password(args) -> int:
    from .api.auth import UserStore

    backend = None
    dsn = os.environ.get("BREEZY_DATABASE_URL", "").strip()
    if dsn:
        from .api.pgstore import PostgresBackend
        try:
            backend = PostgresBackend(dsn)
        except Exception as exc:  # noqa: BLE001 - report plainly
            print(f"error: database unavailable: {type(exc).__name__}: {exc}",
                  file=sys.stderr)
            return 2
    store = UserStore(Path(args.data_dir) / "users.json", backend=backend)
    password = args.password
    if not password:
        import getpass
        password = getpass.getpass("New password: ")
    try:
        user = store.set_password(args.user, password)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    where = "Supabase Postgres" if backend is not None else str(store.path)
    print(f"password changed for: {user.username} <{user.email}> in {where}")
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
            sp.add_argument("--csv", default=None, help="OHLCV CSV file (overrides --source)")
            sp.add_argument("--source", default="synthetic", choices=["synthetic", "live"],
                            help="synthetic (default) or live public market data via ccxt")
            sp.add_argument("--market-venue", default="okx",
                            help="venue for --source live (okx, kraken, coinbase, binance)")
            sp.add_argument("--symbol", default="BTC/USDT")
            sp.add_argument("--bars", type=int, default=1500)
            sp.add_argument("--seed", type=int, default=42)
            sp.add_argument("--interval", default="1h", choices=["5m", "15m", "1h", "1d"])

    b = sub.add_parser("backtest", help="run one historical simulation")
    common(b)
    b.add_argument("--json", default=None)
    b.add_argument("--report-csv", default=None,
                   help="write a CSV report (summary, trades, equity curve) to this path")
    b.set_defaults(func=cmd_backtest)

    v = sub.add_parser("validate", help="walk-forward, sensitivity, stressed costs, promotion gate")
    common(v)
    v.add_argument("--train", type=int, default=None,
                   help="train bars per window (default 600 for 1d, 500 for shorter bars)")
    v.add_argument("--test", type=int, default=None,
                   help="test bars per window (default 300 for 1d, 250 for shorter bars)")
    v.add_argument("--purge", type=int, default=None,
                   help="purge bars between train and test (default 24)")
    v.add_argument("--min-trades", type=int, default=None)
    v.add_argument("--json", default=None)
    v.set_defaults(func=cmd_validate)

    a = sub.add_parser("assistant", help="ask the assistant from the terminal (built-in or hosted model)")
    a.add_argument("--question", required=True)
    a.add_argument("--context-json", default=None,
                   help="path to a JSON file with a backtest result to explain")
    a.set_defaults(func=cmd_assistant)

    pa = sub.add_parser("paper", help="run the paper-trading engine on a candle stream")
    common(pa)
    pa.set_defaults(func=cmd_paper)

    f = sub.add_parser("fetch-data", help="download real public candles and save them as CSV")
    f.add_argument("--venue", default="okx", help="okx, kraken, coinbase, binance")
    f.add_argument("--symbol", default="BTC/USDT")
    f.add_argument("--interval", default="1h", choices=["5m", "15m", "1h", "4h", "1d"])
    f.add_argument("--bars", type=int, default=1000)
    f.add_argument("--out", default=None)
    f.add_argument("--data-dir", default="data")
    f.set_defaults(func=cmd_fetch_data)

    va = sub.add_parser("verify-adapter", help="check the ccxt live adapter (public checks; testnet orders if keys are set)")
    va.add_argument("--venue", default="okx")
    va.add_argument("--symbol", default="BTC/USDT")
    va.add_argument("--sandbox", action="store_true",
                    help="use the venue testnet/sandbox (required for order checks)")
    va.add_argument("--allow-mainnet-orders", action="store_true",
                    help="override the safety block and allow orders with live keys")
    va.set_defaults(func=cmd_verify_adapter)

    s = sub.add_parser("serve", help="start the API control plane and dashboard")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8000)
    s.set_defaults(func=cmd_serve)

    cu = sub.add_parser("create-user", help="create a dashboard account in the local user store")
    cu.add_argument("--username", required=True)
    cu.add_argument("--email", required=True)
    cu.add_argument("--password", default=None, help="password (asked on the terminal if omitted)")
    cu.add_argument("--role", default="admin", choices=["admin", "trader", "viewer", "auditor"])
    cu.add_argument("--tenant", default=None, help="workspace id (one is generated if omitted)")
    cu.add_argument("--data-dir", default="data")
    cu.set_defaults(func=cmd_create_user)

    sp = sub.add_parser("set-password", help="change the password of an existing account")
    sp.add_argument("--user", required=True, help="username or email of the account")
    sp.add_argument("--password", default=None, help="new password (asked on the terminal if omitted)")
    sp.add_argument("--data-dir", default="data")
    sp.set_defaults(func=cmd_set_password)
    return p


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
