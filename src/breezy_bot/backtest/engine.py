"""Event-driven, bar-based backtest engine with realistic costs.

Execution model (documented for honesty):
- Strategy intents emitted at bar close are filled at the NEXT bar's open
  (market orders) or, for limit orders, if the next bar's range touches the
  limit price (maker fill at the limit price). Unfilled limits are canceled
  after one bar (quote-refresh model).
- Market orders pay half-spread + slippage (taker). Fees apply to every fill.
- Spot constraints: sells without a position are rejected; buys are shrunk to
  affordable size (no leverage, no shorting unless enabled).
- If a RiskPolicy is supplied, every intent passes the same fail-closed risk
  engine used in paper/live mode at execution time.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime
from decimal import ROUND_DOWN, Decimal
from typing import Any, Optional

from ..config import RiskPolicy
from ..core import (
    Candle, Fill, OrderIntent, OrderType, Side, Strategy, StrategyState, ZERO, dec,
    floor_to_step,
)
from ..marketdata import data_fingerprint
from ..risk.engine import Reason, RiskContext, RiskEngine
from ..portfolio.account import Account
from .metrics import compute_metrics, returns_from_equity

QTY_STEP = Decimal("0.00001")


@dataclass
class BacktestConfig:
    starting_cash: Decimal = Decimal("10000")
    maker_fee_bps: Decimal = Decimal("10")
    taker_fee_bps: Decimal = Decimal("10")
    half_spread_bps: Decimal = Decimal("5")
    slippage_bps: Decimal = Decimal("2")
    periods_per_year: float = 8760.0
    risk_policy: Optional[RiskPolicy] = None
    allow_short: bool = False
    min_notional: Decimal = Decimal("1")

    def stressed_costs(self, multiplier: Decimal = Decimal("2")) -> "BacktestConfig":
        return BacktestConfig(
            starting_cash=self.starting_cash,
            maker_fee_bps=self.maker_fee_bps * multiplier,
            taker_fee_bps=self.taker_fee_bps * multiplier,
            half_spread_bps=self.half_spread_bps * multiplier,
            slippage_bps=self.slippage_bps * multiplier,
            periods_per_year=self.periods_per_year,
            risk_policy=self.risk_policy,
            allow_short=self.allow_short,
            min_notional=self.min_notional,
        )


@dataclass
class PendingIntent:
    intent: OrderIntent


@dataclass
class BacktestResult:
    strategy_name: str
    params: dict[str, Any]
    data_hash: str
    metrics: dict[str, Any]
    equity_curve: list[tuple[datetime, Decimal]]
    returns: list[float]
    fills: list[Fill]
    trade_pnls: list[Decimal]
    rejected: list[dict[str, Any]]
    warnings: list[str] = field(default_factory=list)
    periods_per_year: float = 8760.0

    def to_dict(self) -> dict[str, Any]:
        m = {k: (v if not isinstance(v, float) or math.isfinite(v) else str(v))
             for k, v in self.metrics.items()}
        return {
            "strategy": self.strategy_name, "params": self.params, "data_hash": self.data_hash,
            "metrics": m, "rejected_count": len(self.rejected), "warnings": self.warnings,
            "fills": [f.to_dict() if hasattr(f, "to_dict") else str(f) for f in self.fills],
        }


def _price_with_costs(mid: Decimal, side: Side, cost_bps: Decimal) -> Decimal:
    adj = mid * cost_bps / Decimal(10_000)
    return mid + adj if side == Side.BUY else mid - adj


def run_backtest(
    strategy: Strategy,
    candles: list[Candle],
    config: Optional[BacktestConfig] = None,
    *,
    symbol: Optional[str] = None,
) -> BacktestResult:
    config = config or BacktestConfig()
    if len(candles) < 2:
        raise ValueError("need at least 2 candles")
    symbol = symbol or candles[0].symbol
    candles = [c for c in candles if c.symbol == symbol]
    if len(candles) < 2:
        raise ValueError("not enough candles for symbol")

    account = Account(config.starting_cash)
    risk: Optional[RiskEngine] = None
    if config.risk_policy is not None:
        risk = RiskEngine(config.risk_policy, kill_switch=None, check_id_prefix="bt")

    strategy.on_start()
    fills: list[Fill] = []
    trade_pnls: list[Decimal] = []
    rejected: list[dict[str, Any]] = []
    warnings: list[str] = []
    equity_curve: list[tuple[datetime, Decimal]] = [(candles[0].ts, config.starting_cash)]
    pending: list[PendingIntent] = []
    current_day = candles[0].ts.date()
    prev_close: Optional[Decimal] = None
    exposure_sum = Decimal("0")
    exposure_count = 0
    signal_ts = candles[0].ts

    def spot_position(sym: str) -> Decimal:
        return account.positions.get(sym, ZERO)

    def execute(intent: OrderIntent, ref_price: Decimal, exec_price: Decimal,
                liquidity: str, ts: datetime, bar_low: Decimal, bar_high: Decimal) -> None:
        nonlocal trade_pnls
        if intent.symbol != symbol:
            rejected.append({"ts": ts.isoformat(), "reason": "WRONG_SYMBOL",
                             "symbol": intent.symbol})
            strategy.on_order_rejected(intent, "WRONG_SYMBOL")
            return
        # Risk gate at execution time (uses the execution-time reference price).
        if risk is not None:
            eq = account.equity({symbol: ref_price})
            ctx = RiskContext(
                now=ts, equity=eq, peak_equity=max(account.peak_equity, eq),
                day_start_equity=account.day_start_equity,
                daily_pnl=eq - account.day_start_equity,
                positions={symbol: account.positions.get(symbol, ZERO)},
                last_prices={symbol: ref_price}, last_price_ts={symbol: ts},
                open_orders_count=0, open_orders_notional=ZERO, orders_last_minute=0,
            )
            decision = risk.evaluate(intent, ctx)
            if not decision.approved:
                rejected.append({"ts": ts.isoformat(), "reason": decision.reason.value,
                                 "message": decision.message, "symbol": symbol,
                                 "side": intent.side.value, "qty": str(intent.qty)})
                strategy.on_order_rejected(intent, decision.reason.value)
                return

        qty = intent.qty
        fee_bps = config.taker_fee_bps if liquidity == "taker" else config.maker_fee_bps
        fee_rate = fee_bps / Decimal(10_000)

        if intent.side == Side.SELL:
            pos = spot_position(symbol)
            if pos <= ZERO:
                if not config.allow_short:
                    rejected.append({"ts": ts.isoformat(), "reason": "NO_POSITION",
                                     "symbol": symbol})
                    strategy.on_order_rejected(intent, "NO_POSITION")
                    return
            elif qty > pos:
                qty = floor_to_step(pos, QTY_STEP)
                if qty <= ZERO:
                    return
            if qty * exec_price < config.min_notional:
                return
        else:
            # Shrink buy to what cash allows (no leverage).
            max_qty = account.cash / (exec_price * (1 + fee_rate)) if exec_price > ZERO else ZERO
            max_qty = floor_to_step(max_qty, QTY_STEP)
            if qty > max_qty:
                qty = max_qty
            if qty <= ZERO or qty * exec_price < config.min_notional:
                rejected.append({"ts": ts.isoformat(), "reason": "INSUFFICIENT_BALANCE",
                                 "symbol": symbol})
                strategy.on_order_rejected(intent, "INSUFFICIENT_BALANCE")
                return

        notional = exec_price * qty
        fee = notional * fee_rate
        fill = Fill(
            client_order_id=f"bt-{len(fills) + 1:08d}", symbol=symbol, side=intent.side,
            qty=qty, price=exec_price, fee=fee, ts=ts, venue="backtest",
            liquidity=liquidity,
        )
        before_realized = account.realized_pnl
        account.apply_fill(fill)
        realized_delta = account.realized_pnl - before_realized
        if realized_delta != ZERO:
            trade_pnls.append(realized_delta - fee)
        fills.append(fill)
        strategy.on_fill(fill)

    for i, bar in enumerate(candles):
        ts = bar.ts
        if ts.date() != current_day:
            account.start_new_day({symbol: prev_close or bar.open}, ts)
            current_day = ts.date()

        # 1) Execute intents from the previous bar against this bar.
        pending_market = [p.intent for p in pending if p.intent.order_type == OrderType.MARKET]
        pending_limit = [p.intent for p in pending if p.intent.order_type == OrderType.LIMIT]
        pending = []

        for intent in pending_market:
            cost_bps = config.half_spread_bps + config.slippage_bps
            exec_price = _price_with_costs(bar.open, intent.side, cost_bps)
            execute(intent, bar.open, exec_price, "taker", ts, bar.low, bar.high)

        for intent in pending_limit:
            assert intent.price is not None
            touched = (
                intent.side == Side.BUY and bar.low <= intent.price
            ) or (
                intent.side == Side.SELL and bar.high >= intent.price
            )
            if touched:
                execute(intent, bar.close, intent.price, "maker", ts, bar.low, bar.high)
            else:
                rejected.append({"ts": ts.isoformat(), "reason": "LIMIT_NOT_FILLED",
                                 "symbol": symbol, "side": intent.side.value,
                                 "price": str(intent.price)})
        # 2) Mark to market at close.
        equity = account.mark({symbol: bar.close}, ts)
        pos = account.positions.get(symbol, ZERO)
        marked = abs(pos * bar.close)
        exposure_sum += (marked / equity if equity > 0 else ZERO)
        exposure_count += 1
        equity_curve.append((ts, equity))
        prev_close = bar.close

        # 3) Strategy decision on bar close.
        state = StrategyState(equity=equity, position=pos, prices={symbol: bar.close})
        intents = strategy.on_bar(bar, state) or []
        for intent in intents:
            if intent.symbol != symbol:
                rejected.append({"ts": ts.isoformat(), "reason": "WRONG_SYMBOL",
                                 "symbol": intent.symbol})
                continue
            if intent.expiry is not None and intent.expiry <= ts:
                continue
            pending.append(PendingIntent(intent))
        signal_ts = ts

    if pending:
        warnings.append(f"{len(pending)} intent(s) emitted on the last bar were not executed")

    metrics = compute_metrics(equity_curve, fills, trade_pnls, config.periods_per_year,
                              config.starting_cash)
    metrics["exposure_avg_pct"] = (
        float(exposure_sum / exposure_count * Decimal(100)) if exposure_count else 0.0
    )
    if len(candles) < 200:
        warnings.append("short sample: metrics have wide error bars")
    equity_curve = [(candles[0].ts, config.starting_cash)] + [(ts, eq) for ts, eq in equity_curve[1:]]
    returns = returns_from_equity([float(e) for _, e in equity_curve])
    return BacktestResult(
        strategy_name=getattr(strategy, "name", type(strategy).__name__),
        params=dict(strategy.params), data_hash=data_fingerprint(candles),
        metrics=metrics, equity_curve=equity_curve, returns=returns, fills=fills,
        trade_pnls=trade_pnls, rejected=rejected, warnings=warnings,
        periods_per_year=config.periods_per_year,
    )
