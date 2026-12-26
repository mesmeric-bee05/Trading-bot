"""Fail-closed pre-trade risk engine.

Rules:
- Every order intent passes through ``RiskEngine.evaluate`` before execution.
- Missing or stale context is a rejection, never a pass.
- Every rejection has a stable machine-readable reason code.
- Reduce-only and position-reducing orders are allowed to cut risk even when a
  loss limit is breached (but never past an active kill switch).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Optional

from ..config import RiskPolicy
from ..core import OrderIntent, OrderType, Side, ZERO, dec, ensure_utc
from .killswitch import KillSwitch


class Reason(str, Enum):
    APPROVED = "APPROVED"
    INVALID_ORDER = "INVALID_ORDER"
    KILL_SWITCH_ACTIVE = "KILL_SWITCH_ACTIVE"
    SYMBOL_BLOCKED = "SYMBOL_BLOCKED"
    SYMBOL_NOT_ALLOWED = "SYMBOL_NOT_ALLOWED"
    VENUE_NOT_ALLOWED = "VENUE_NOT_ALLOWED"
    VENUE_UNHEALTHY = "VENUE_UNHEALTHY"
    EQUITY_UNKNOWN = "EQUITY_UNKNOWN"
    MARKET_DATA_UNAVAILABLE = "MARKET_DATA_UNAVAILABLE"
    STALE_DATA = "STALE_DATA"
    PRICE_COLLAR = "PRICE_COLLAR"
    MIN_NOTIONAL = "MIN_NOTIONAL"
    MAX_ORDER_NOTIONAL = "MAX_ORDER_NOTIONAL"
    ORDER_RATE_LIMIT = "ORDER_RATE_LIMIT"
    MAX_OPEN_ORDERS = "MAX_OPEN_ORDERS"
    DAILY_LOSS_LIMIT = "DAILY_LOSS_LIMIT"
    DRAWDOWN_LIMIT = "DRAWDOWN_LIMIT"
    POSITION_LIMIT = "POSITION_LIMIT"
    GROSS_EXPOSURE_LIMIT = "GROSS_EXPOSURE_LIMIT"
    LEVERAGE_LIMIT = "LEVERAGE_LIMIT"


@dataclass
class RiskContext:
    """Snapshot of account and market state used for one decision."""

    now: datetime
    equity: Decimal
    peak_equity: Decimal
    day_start_equity: Decimal
    daily_pnl: Decimal
    positions: dict[str, Decimal] = field(default_factory=dict)
    last_prices: dict[str, Decimal] = field(default_factory=dict)
    last_price_ts: dict[str, datetime] = field(default_factory=dict)
    open_orders_count: int = 0
    open_orders_notional: Decimal = ZERO
    orders_last_minute: int = 0
    venue_healthy: bool = True
    market_data_ok: bool = True

    def __post_init__(self) -> None:
        ensure_utc(self.now)


@dataclass
class CheckResult:
    reason: Reason
    passed: bool
    detail: str = ""
    headroom: Optional[Decimal] = None


@dataclass
class RiskDecision:
    approved: bool
    reason: Reason
    message: str
    checks: list[CheckResult] = field(default_factory=list)
    shadow_breach: bool = False
    check_id: str = ""
    details: dict[str, str] = field(default_factory=dict)

    @property
    def failed_reasons(self) -> list[Reason]:
        return [c.reason for c in self.checks if not c.passed]


class RiskEngine:
    def __init__(self, policy: RiskPolicy, kill_switch: Optional[KillSwitch] = None,
                 check_id_prefix: str = "rc") -> None:
        self.policy = policy
        self.kill_switch = kill_switch
        self._prefix = check_id_prefix
        self._counter = 0

    def evaluate(self, intent: OrderIntent, ctx: RiskContext) -> RiskDecision:
        p = self.policy
        checks: list[CheckResult] = []

        def add(reason: Reason, passed: bool, detail: str = "",
                headroom: Optional[Decimal] = None) -> None:
            checks.append(CheckResult(reason, passed, detail, headroom))

        # 1. Structural validity -------------------------------------------------
        valid = intent.qty > ZERO and intent.symbol and intent.venue
        if intent.order_type == OrderType.LIMIT:
            valid = valid and intent.price is not None and intent.price > ZERO
        add(Reason.INVALID_ORDER, valid, "" if valid else "invalid quantity, symbol, or price")
        if not valid:
            return self._finish(intent, ctx, checks)

        # 2. Kill switch (always wins, including reduce-only) --------------------
        killed = self._kill_active(intent)
        add(Reason.KILL_SWITCH_ACTIVE, not killed,
            "kill switch active" if killed else "")
        if killed:
            return self._finish(intent, ctx, checks)

        # 3. Lists and venue ------------------------------------------------------
        add(Reason.SYMBOL_BLOCKED, intent.symbol not in p.blocked_symbols,
            f"{intent.symbol} is blocked")
        in_allow = (intent.symbol in p.allowed_symbols) if p.allowed_symbols else True
        add(Reason.SYMBOL_NOT_ALLOWED, in_allow, f"{intent.symbol} not in allowed symbols")
        venue_ok = (intent.venue in p.allowed_venues) if p.allowed_venues else True
        add(Reason.VENUE_NOT_ALLOWED, venue_ok, f"venue {intent.venue} not allowed")
        add(Reason.VENUE_UNHEALTHY, ctx.venue_healthy,
            "venue connection unhealthy" if not ctx.venue_healthy else "")

        # 4. Reference price ------------------------------------------------------
        ref_price = ctx.last_prices.get(intent.symbol)
        ref_ts = ctx.last_price_ts.get(intent.symbol)
        has_price = ref_price is not None and ref_price > ZERO
        if not has_price or not ctx.market_data_ok:
            add(Reason.MARKET_DATA_UNAVAILABLE, False, "no usable reference price")
            return self._finish(intent, ctx, checks)
        assert ref_price is not None


        # 5. Equity --------------------------------------------------------------
        equity_ok = ctx.equity > ZERO and ctx.peak_equity > ZERO and ctx.day_start_equity > ZERO
        add(Reason.EQUITY_UNKNOWN, equity_ok, "equity snapshot unknown or non-positive")
        if not equity_ok:
            return self._finish(intent, ctx, checks)

        # 6. Data freshness ------------------------------------------------------
        if p.require_fresh_data:
            fresh = False
            age_s = None
            if ref_ts is not None:
                age_s = dec((ctx.now - ref_ts).total_seconds())
                fresh = age_s <= p.max_data_age_seconds
            add(Reason.STALE_DATA, fresh,
                f"data age {age_s}s > {p.max_data_age_seconds}s" if not fresh else "",
                headroom=(p.max_data_age_seconds - age_s) if age_s is not None else None)

        # 7. Price collar --------------------------------------------------------
        order_price = intent.price if intent.order_type == OrderType.LIMIT else ref_price
        assert order_price is not None
        deviation_pct = abs(order_price - ref_price) / ref_price * Decimal(100)
        add(Reason.PRICE_COLLAR, deviation_pct <= p.price_collar_pct,
            f"price deviation {deviation_pct:.4f}% > {p.price_collar_pct}%",
            headroom=p.price_collar_pct - deviation_pct)

        # 8. Notional limits -----------------------------------------------------
        notional = order_price * intent.qty
        add(Reason.MIN_NOTIONAL, notional >= p.min_order_notional,
            f"notional {notional} < {p.min_order_notional}")
        add(Reason.MAX_ORDER_NOTIONAL, notional <= p.max_order_notional,
            f"notional {notional} > {p.max_order_notional}",
            headroom=p.max_order_notional - notional)

        # 9. Rate and open order limits -----------------------------------------
        add(Reason.ORDER_RATE_LIMIT, ctx.orders_last_minute < p.max_orders_per_minute,
            f"{ctx.orders_last_minute} orders in the last minute >= {p.max_orders_per_minute}")
        add(Reason.MAX_OPEN_ORDERS, ctx.open_orders_count < p.max_open_orders,
            f"{ctx.open_orders_count} open orders >= {p.max_open_orders}")

        # 10. Loss limits. Reducing orders may still pass; new risk may not.
        current_pos = ctx.positions.get(intent.symbol, ZERO)
        reduces = (intent.reduce_only or (current_pos != ZERO
                   and intent.side.sign != (1 if current_pos > ZERO else -1)))
        daily_loss_limit = -ctx.day_start_equity * p.max_daily_loss_pct / Decimal(100)
        daily_ok = ctx.daily_pnl >= daily_loss_limit
        add(Reason.DAILY_LOSS_LIMIT, daily_ok or reduces,
            f"daily P&L {ctx.daily_pnl} below limit {daily_loss_limit}",
            headroom=ctx.daily_pnl - daily_loss_limit)
        dd_pct = (ctx.peak_equity - ctx.equity) / ctx.peak_equity * Decimal(100)
        dd_ok = dd_pct <= p.max_drawdown_pct
        add(Reason.DRAWDOWN_LIMIT, dd_ok or reduces,
            f"drawdown {dd_pct:.2f}% > {p.max_drawdown_pct}%",
            headroom=p.max_drawdown_pct - dd_pct)

        # 11. Position and exposure limits. Reductions always pass these.
        if not reduces:
            pos_after = current_pos + intent.side.sign * intent.qty
            pos_after_notional = abs(pos_after) * ref_price
            add(Reason.POSITION_LIMIT, pos_after_notional <= p.max_position_notional_per_symbol,
                f"position notional {pos_after_notional} > {p.max_position_notional_per_symbol}",
                headroom=p.max_position_notional_per_symbol - pos_after_notional)

            gross = ctx.open_orders_notional + pos_after_notional
            for sym, q in ctx.positions.items():
                if sym == intent.symbol:
                    continue
                px = ctx.last_prices.get(sym, ZERO)
                gross += abs(q) * px
            max_gross = min(p.max_gross_exposure,
                            ctx.equity * p.max_position_pct_equity / Decimal(100))
            add(Reason.GROSS_EXPOSURE_LIMIT, gross <= max_gross,
                f"gross exposure after trade {gross} > {max_gross}",
                headroom=max_gross - gross)
            lev_cap = ctx.equity * p.leverage_limit
            add(Reason.LEVERAGE_LIMIT, gross <= lev_cap,
                f"gross exposure {gross} > equity * leverage limit {lev_cap}",
                headroom=lev_cap - gross)

        return self._finish(intent, ctx, checks)

    def _kill_active(self, intent: OrderIntent) -> bool:
        if self.kill_switch is None:
            return False
        return self.kill_switch.is_blocked(
            venue=intent.venue, symbol=intent.symbol, strategy_id=intent.strategy_id
        )

    def _finish(self, intent: OrderIntent, ctx: RiskContext,
                checks: list[CheckResult]) -> RiskDecision:
        self._counter += 1
        check_id = f"{self._prefix}-{self._counter:08d}"
        failed = [c for c in checks if not c.passed]
        if not failed:
            return RiskDecision(True, Reason.APPROVED, "approved", checks, False, check_id)
        first = failed[0]
        if self.policy.shadow_mode:
            return RiskDecision(
                True, first.reason,
                f"(shadow) would reject: {first.reason.value}: {first.detail}",
                checks, True, check_id,
                details={"shadow_reasons": ",".join(r.reason.value for r in failed)},
            )
        return RiskDecision(
            False, first.reason, f"{first.reason.value}: {first.detail}",
            checks, False, check_id,
        )
