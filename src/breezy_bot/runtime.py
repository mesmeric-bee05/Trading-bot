"""Paper trading runtime: real order path (risk -> OMS -> connector) with a simulated venue."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Optional

from .config import RiskPolicy
from .connectors.paper import PaperExchange
from .core import Candle, Fill, OrderIntent, Strategy, StrategyState, ZERO, dec
from .observability import Metrics
from .oms.order_manager import OrderManager
from .oms.reconcile import Reconciler, ReconciliationReport
from .portfolio.account import Account
from .risk.engine import RiskContext, RiskEngine
from .risk.killswitch import KillSwitch
from .security.audit import AuditLog


@dataclass
class PaperRunResult:
    equity_curve: list[tuple] = field(default_factory=list)
    fills: list[Fill] = field(default_factory=list)
    rejected: list[dict] = field(default_factory=list)
    reconciliation: Optional[ReconciliationReport] = None


class PaperTradingEngine:
    """Uses the exact risk engine and order manager as the live path.

    Only the venue connector (PaperExchange) and market data source differ.
    """

    def __init__(
        self,
        strategy: Strategy,
        policy: RiskPolicy,
        starting_cash: Decimal = Decimal("10000"),
        *,
        connector: Optional[PaperExchange] = None,
        kill_switch: Optional[KillSwitch] = None,
        audit: Optional[AuditLog] = None,
        metrics: Optional[Metrics] = None,
    ) -> None:
        self.strategy = strategy
        self.policy = policy
        self.connector = connector or PaperExchange(starting_cash=starting_cash)
        if not self.connector.is_healthy():
            self.connector.connect()
        self.kill_switch = kill_switch
        self.audit = audit
        self.metrics = metrics or Metrics()
        self.account = Account(starting_cash)
        self.risk = RiskEngine(policy, kill_switch=kill_switch)
        self.oms = OrderManager(self.risk, self.connector, audit=audit)
        self.reconciler = Reconciler(self.oms, self.connector)
        self.rejected: list[dict] = []
        self.strategy.on_start()
        self._current_day = None

    def _sync_open(self) -> list[Fill]:
        applied: list[Fill] = []
        for order in list(self.oms.open_orders()):
            fills = self.oms.sync(order.client_order_id)
            for fill in fills:
                self.account.apply_fill(fill)
                self.strategy.on_fill(fill)
                applied.append(fill)
        return applied

    def _risk_context(self, symbol: str, price: Decimal, ts) -> RiskContext:
        eq = self.account.equity({symbol: price})
        return RiskContext(
            now=ts, equity=eq, peak_equity=max(self.account.peak_equity, eq),
            day_start_equity=self.account.day_start_equity,
            daily_pnl=eq - self.account.day_start_equity,
            positions=dict(self.account.positions),
            last_prices={**self.account.last_prices, symbol: price},
            last_price_ts={symbol: ts},
            open_orders_count=len(self.oms.open_orders()),
            open_orders_notional=self.oms.open_notional({symbol: price}),
            orders_last_minute=self.oms.orders_in_last_minute(ts),
            venue_healthy=self.connector.is_healthy(),
        )

    def on_candle(self, candle: Candle) -> list[Fill]:
        step_fills: list[Fill] = []
        # 1) Venue receives the bar: price updates and resting limits may fill.
        self.connector.on_candle(candle)
        step_fills.extend(self._sync_open())

        # 2) Day boundary.
        if self._current_day != candle.ts.date():
            self.account.start_new_day({candle.symbol: candle.close}, candle.ts)
            self._current_day = candle.ts.date()

        # 3) Mark to market and ask the strategy.
        eq = self.account.mark({candle.symbol: candle.close}, candle.ts)
        self.metrics.set("trading_equity", float(eq))
        state = StrategyState(
            equity=eq, position=self.account.positions.get(candle.symbol, ZERO),
            prices={candle.symbol: candle.close},
        )
        intents = self.strategy.on_bar(candle, state) or []
        ctx = self._risk_context(candle.symbol, candle.close, candle.ts)
        for intent in intents:
            order, fills = self.oms.submit(intent, ctx)
            if order.reject_reason and not fills and order.state.value == "REJECTED":
                self.rejected.append({
                    "ts": candle.ts.isoformat(), "client_order_id": order.client_order_id,
                    "reason": order.reject_reason,
                })
                self.metrics.inc("risk_engine_pretrade_rejections_total",
                                 labels={"reason": order.reject_reason})
                self.strategy.on_order_rejected(intent, order.reject_reason)
                continue
            for fill in fills:
                self.account.apply_fill(fill)
                self.strategy.on_fill(fill)
                self.metrics.inc("trading_fills_total")
                step_fills.append(fill)
            # Refresh context so the next intent sees this fill.
            ctx = self._risk_context(candle.symbol, candle.close, candle.ts)
        return step_fills

    def run(self, candles: list[Candle], reconcile_at_end: bool = True) -> PaperRunResult:
        fills: list[Fill] = []
        for candle in candles:
            fills.extend(self.on_candle(candle))
        recon = None
        if reconcile_at_end:
            recon = self.reconciler.reconcile(self.account.positions)
            self.metrics.set("reconciliation_ok", 1 if recon.ok else 0)
        return PaperRunResult(
            equity_curve=list(self.account.equity_curve), fills=fills,
            rejected=list(self.rejected), reconciliation=recon,
        )
