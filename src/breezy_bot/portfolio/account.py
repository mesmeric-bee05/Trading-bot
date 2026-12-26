"""Account, positions, P&L, high-water mark, and equity curve."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Optional

from ..core import Fill, ZERO, dec, utcnow


@dataclass
class AccountSnapshot:
    ts: datetime
    cash: Decimal
    equity: Decimal
    positions: dict[str, Decimal]
    realized_pnl: Decimal
    unrealized_pnl: Decimal
    fees_paid: Decimal
    peak_equity: Decimal
    day_start_equity: Decimal
    daily_pnl: Decimal
    drawdown_pct: Decimal


class Account:
    """Single-currency margin-style accounting; works for spot and perps.

    - Quantity is signed (positive = long, negative = short).
    - Cash changes by -side*qty*price - fee on each fill.
    - Equity = cash + sum(position * mark price).
    """

    def __init__(self, starting_cash: Decimal | str | float, quote_currency: str = "USDT") -> None:
        self.starting_cash = dec(starting_cash)
        if self.starting_cash <= ZERO:
            raise ValueError("starting cash must be positive")
        self.quote_currency = quote_currency
        self.cash: Decimal = self.starting_cash
        self.positions: dict[str, Decimal] = {}
        self.avg_entry: dict[str, Decimal] = {}
        self.realized_pnl: Decimal = ZERO
        self.fees_paid: Decimal = ZERO
        self.fills: list[Fill] = []
        self.equity_curve: list[tuple[datetime, Decimal]] = []
        self.peak_equity: Decimal = self.starting_cash
        self.day_start_equity: Decimal = self.starting_cash
        self.last_prices: dict[str, Decimal] = {}

    # -- accounting --------------------------------------------------------
    def apply_fill(self, fill: Fill) -> None:
        sign = fill.side.sign
        qty = fill.qty
        price = fill.price
        sym = fill.symbol
        pos = self.positions.get(sym, ZERO)
        avg = self.avg_entry.get(sym, ZERO)

        if pos == ZERO or (pos > ZERO) == (sign > 0):
            # Opening or adding.
            new_pos = pos + sign * qty
            self.avg_entry[sym] = (avg * abs(pos) + price * qty) / abs(new_pos)
            self.positions[sym] = new_pos
        else:
            # Reducing or flipping.
            closable = min(abs(pos), qty)
            direction = 1 if pos > ZERO else -1
            self.realized_pnl += (price - avg) * closable * direction
            new_pos = pos + sign * qty
            if abs(sign * qty) > abs(pos):
                # Flipped: the excess opens the opposite side at fill price.
                self.avg_entry[sym] = price
            self.positions[sym] = new_pos
            if new_pos == ZERO:
                self.avg_entry.pop(sym, None)

        self.cash -= sign * qty * price
        self.cash -= fill.fee
        self.fees_paid += fill.fee
        self.fills.append(fill)
        self.last_prices[sym] = price

    def mark(self, prices: dict[str, Decimal], ts: Optional[datetime] = None) -> Decimal:
        self.last_prices.update({k: dec(v) for k, v in prices.items()})
        equity = self.cash
        for sym, qty in self.positions.items():
            if qty != ZERO:
                px = self.last_prices.get(sym)
                if px is None:
                    raise ValueError(f"missing mark price for open position {sym}")
                equity += qty * px
        self.peak_equity = max(self.peak_equity, equity)
        self.equity_curve.append((ts or utcnow(), equity))
        return equity

    def start_new_day(self, prices: dict[str, Decimal], ts: Optional[datetime] = None) -> None:
        """Reset the daily loss baseline at the UTC day boundary."""
        self.day_start_equity = self.mark(prices, ts)

    # -- views -------------------------------------------------------------
    def unrealized_pnl(self, prices: Optional[dict[str, Decimal]] = None) -> Decimal:
        px_map = {**self.last_prices, **(prices or {})}
        total = ZERO
        for sym, qty in self.positions.items():
            if qty != ZERO:
                px = px_map.get(sym)
                if px is not None:
                    total += (px - self.avg_entry.get(sym, px)) * qty
        return total

    def equity(self, prices: Optional[dict[str, Decimal]] = None) -> Decimal:
        px_map = {**self.last_prices, **(prices or {})}
        eq = self.cash
        for sym, qty in self.positions.items():
            if qty != ZERO:
                px = px_map.get(sym)
                if px is not None:
                    eq += qty * px
        return eq

    def snapshot(self, prices: Optional[dict[str, Decimal]] = None,
                 ts: Optional[datetime] = None) -> AccountSnapshot:
        eq = self.equity(prices)
        peak = max(self.peak_equity, eq)
        dd = (peak - eq) / peak * Decimal(100) if peak > ZERO else ZERO
        return AccountSnapshot(
            ts=ts or utcnow(), cash=self.cash, equity=eq, positions=dict(self.positions),
            realized_pnl=self.realized_pnl, unrealized_pnl=self.unrealized_pnl(prices),
            fees_paid=self.fees_paid, peak_equity=peak, day_start_equity=self.day_start_equity,
            daily_pnl=eq - self.day_start_equity, drawdown_pct=dd,
        )
