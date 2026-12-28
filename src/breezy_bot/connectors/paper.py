"""Paper exchange: a deterministic, in-memory venue simulator.

It is used for paper trading and tests. It is NOT a matching-engine replica:
fills are modelled with a cost model (spread, slippage, fees) and must not be
read as evidence that a strategy will fill at these prices live.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Optional

from ..core import (
    Candle, Fill, OrderAck, OrderState, OrderType, TimeInForce, Side, ZERO, dec, utcnow,
)
from .base import ConnectorOrderResult, ExchangeConnector, VenueOrderState


@dataclass(frozen=True)
class CostModel:
    """All costs in basis points of notional."""

    maker_fee_bps: Decimal = Decimal("10")
    taker_fee_bps: Decimal = Decimal("10")
    half_spread_bps: Decimal = Decimal("5")
    slippage_bps: Decimal = Decimal("2")

    def execution_price(self, side: Side, mid: Decimal, liquidity: str) -> Decimal:
        spread = mid * self.half_spread_bps / Decimal(10_000)
        slip = mid * self.slippage_bps / Decimal(10_000) if liquidity == "taker" else ZERO
        return (mid + spread + slip) if side == Side.BUY else (mid - spread - slip)

    def fee(self, notional: Decimal, liquidity: str) -> Decimal:
        bps = self.taker_fee_bps if liquidity == "taker" else self.maker_fee_bps
        return abs(notional) * bps / Decimal(10_000)


class _SimOrder:
    __slots__ = ("client_order_id", "symbol", "side", "qty", "order_type", "price",
                 "tif", "post_only", "state", "filled_qty", "avg_price", "fee_paid",
                 "venue_order_id", "created_seq")

    def __init__(self, coid, symbol, side, qty, order_type, price, tif, post_only,
                 created_seq, venue_order_id):
        self.client_order_id = coid
        self.symbol = symbol
        self.side = side
        self.qty = qty
        self.order_type = order_type
        self.price = price
        self.tif = tif
        self.post_only = post_only
        self.state = OrderState.ACKNOWLEDGED
        self.filled_qty = ZERO
        self.avg_price = ZERO
        self.fee_paid = ZERO
        self.venue_order_id = venue_order_id
        self.created_seq = created_seq


class PaperExchange(ExchangeConnector):
    venue = "paper"

    def __init__(self, cost_model: Optional[CostModel] = None, quote_currency: str = "USDT",
                 starting_cash: Decimal = Decimal("10000"), limit_resting: bool = True) -> None:
        self.costs = cost_model or CostModel()
        self.quote_currency = quote_currency
        self.limit_resting = limit_resting
        self._cash: dict[str, Decimal] = {quote_currency: dec(starting_cash)}
        self._positions: dict[str, Decimal] = {}
        self._prices: dict[str, Decimal] = {}
        self._orders: dict[str, _SimOrder] = {}
        self._live_books: dict[str, tuple[Decimal, Decimal]] = {}
        self._fills: list[Fill] = []
        self._seq = 0
        self._connected = False

    # -- lifecycle ---------------------------------------------------------
    def connect(self) -> None:
        self._connected = True

    def close(self) -> None:
        self._connected = False

    def is_healthy(self) -> bool:
        return self._connected

    # -- market data -------------------------------------------------------
    def update_price(self, symbol: str, price: Decimal, ts: Optional[datetime] = None) -> None:
        self._prices[symbol] = dec(price)
        self._match_resting(symbol, ts or utcnow())

    def on_candle(self, candle: Candle) -> None:
        """Process a new candle: resting limits may fill at the close price."""
        self._prices[candle.symbol] = candle.close
        self._match_resting(candle.symbol, candle.ts)

    def get_last_price(self, symbol: str) -> Optional[Decimal]:
        return self._prices.get(symbol)

    def set_live_book(self, symbol: str, bid: Decimal, ask: Decimal) -> None:
        """Use a live order-book quote (best bid / best ask) for taker execution."""
        if bid > ZERO and ask > bid:
            self._live_books[symbol] = (dec(bid), dec(ask))

    def execution_price(self, symbol: str, side: Side, mid: Decimal, liquidity: str) -> Decimal:
        """Price for a taker fill: live best ask/bid when set, else the cost model."""
        book = self._live_books.get(symbol)
        if book is None:
            return self.costs.execution_price(side, mid, liquidity)
        bid, ask = book
        base = ask if side == Side.BUY else bid
        slip = mid * self.costs.slippage_bps / Decimal(10_000) if liquidity == "taker" else ZERO
        return base + slip if side == Side.BUY else base - slip

    # -- balances / positions ---------------------------------------------
    def get_balances(self) -> dict[str, Decimal]:
        return dict(self._cash)

    def get_positions(self) -> dict[str, Decimal]:
        return dict(self._positions)

    @property
    def fills(self) -> list[Fill]:
        return list(self._fills)

    # -- orders ------------------------------------------------------------
    def submit_order(self, client_order_id, symbol, side, qty, order_type, price,
                     time_in_force=TimeInForce.GTC, post_only=False) -> ConnectorOrderResult:
        if not self._connected:
            return ConnectorOrderResult(OrderAck.REJECT, error="not connected")
        if client_order_id in self._orders:
            # Idempotent: return the existing order, never create a duplicate.
            existing = self._orders[client_order_id]
            return ConnectorOrderResult(OrderAck.ACK, existing.venue_order_id)
        side_enum = Side(side) if isinstance(side, str) else side
        qty = dec(qty)
        price = dec(price) if price is not None else None
        mid = self._prices.get(symbol)
        if mid is None:
            return ConnectorOrderResult(OrderAck.REJECT, error=f"no price for {symbol}")
        self._seq += 1
        order = _SimOrder(client_order_id, symbol, side_enum, qty, order_type, price,
                          time_in_force, post_only, self._seq, f"paper-{self._seq}")

        if order_type == OrderType.MARKET:
            if not self._can_afford(order, mid):
                return ConnectorOrderResult(OrderAck.REJECT, error="insufficient balance")
            order.state = OrderState.ACKNOWLEDGED
            self._orders[client_order_id] = order
            self._execute(order, self.execution_price(symbol, side_enum, mid, "taker"), qty,
                          "taker", utcnow())
            return ConnectorOrderResult(OrderAck.ACK, order.venue_order_id)

        # Limit order
        assert price is not None
        crosses = (side_enum == Side.BUY and price >= mid) or (side_enum == Side.SELL and price <= mid)
        if crosses and post_only:
            return ConnectorOrderResult(OrderAck.REJECT, error="post-only order would cross")
        self._orders[client_order_id] = order
        if crosses:
            if not self._can_afford(order, mid):
                order.state = OrderState.REJECTED
                return ConnectorOrderResult(OrderAck.REJECT, error="insufficient balance")
            self._execute(order, price, qty, "taker", utcnow())
        elif not self.limit_resting:
            order.state = OrderState.CANCELED
            return ConnectorOrderResult(OrderAck.ACK, order.venue_order_id)
        else:
            # Resting maker order. Check affordability at limit price.
            if not self._can_afford(order, price):
                order.state = OrderState.REJECTED
                return ConnectorOrderResult(OrderAck.REJECT, error="insufficient balance")
        return ConnectorOrderResult(OrderAck.ACK, order.venue_order_id)

    def cancel_order(self, client_order_id: str, venue_order_id: Optional[str] = None) -> bool:
        order = self._orders.get(client_order_id)
        if order is None or order.state in (OrderState.FILLED, OrderState.CANCELED,
                                             OrderState.REJECTED):
            return False
        order.state = OrderState.CANCELED
        return True

    def get_order(self, client_order_id: str) -> Optional[VenueOrderState]:
        order = self._orders.get(client_order_id)
        if order is None:
            return None
        return VenueOrderState(
            client_order_id=client_order_id, state=order.state,
            filled_qty=order.filled_qty, avg_price=order.avg_price,
            venue_order_id=order.venue_order_id, fee_paid=order.fee_paid,
        )

    # -- internals ---------------------------------------------------------
    def _match_resting(self, symbol: str, ts: datetime) -> None:
        mid = self._prices.get(symbol)
        if mid is None:
            return
        for order in list(self._orders.values()):
            if order.symbol != symbol or order.state != OrderState.ACKNOWLEDGED:
                continue
            if order.order_type != OrderType.LIMIT or order.price is None:
                continue
            # Maker fill: price trades through the limit.
            if order.side == Side.BUY and mid < order.price:
                self._execute(order, order.price, order.qty - order.filled_qty, "maker", ts)
            elif order.side == Side.SELL and mid > order.price:
                self._execute(order, order.price, order.qty - order.filled_qty, "maker", ts)

    def _can_afford(self, order: _SimOrder, ref_price: Decimal) -> bool:
        if order.side == Side.BUY:
            cost = order.qty * ref_price
            fee = self.costs.fee(cost, "taker")
            return self._cash.get(self.quote_currency, ZERO) >= cost + fee
        # Sell: must hold the base asset (spot only, no shorting).
        base = order.symbol.split("/")[0]
        held = self._positions.get(order.symbol, ZERO)
        return held >= order.qty or self._cash.get(base, ZERO) >= order.qty

    def _execute(self, order: _SimOrder, price: Decimal, qty: Decimal, liquidity: str,
                 ts: datetime) -> None:
        if qty <= ZERO:
            return
        price = dec(price)
        qty = dec(qty)
        notional = price * qty
        fee = self.costs.fee(notional, liquidity)
        base, _, _quote = order.symbol.partition("/")
        sign = order.side.sign
        # Update position and cash.
        self._positions[order.symbol] = self._positions.get(order.symbol, ZERO) + sign * qty
        self._cash[self.quote_currency] = (
            self._cash.get(self.quote_currency, ZERO) - sign * notional - fee
        )
        if base not in self._cash:
            self._cash[base] = ZERO
        self._cash[base] = self._cash.get(base, ZERO) + sign * qty

        # Average price and state.
        total_qty = order.filled_qty + qty
        order.avg_price = (order.avg_price * order.filled_qty + price * qty) / total_qty
        order.filled_qty = total_qty
        order.fee_paid = order.fee_paid + fee
        if order.filled_qty >= order.qty:
            order.state = OrderState.FILLED
        else:
            order.state = OrderState.PARTIALLY_FILLED
        self._fills.append(
            Fill(client_order_id=order.client_order_id, symbol=order.symbol, side=order.side,
                 qty=qty, price=price, fee=fee, ts=ts, venue=self.venue, liquidity=liquidity)
        )

    def equity(self, mark_prices: Optional[dict[str, Decimal]] = None) -> Decimal:
        prices = {**self._prices, **(mark_prices or {})}
        total = self._cash.get(self.quote_currency, ZERO)
        for sym, qty in self._positions.items():
            price = prices.get(sym)
            if price is None:
                price = ZERO
            total += qty * price
        # Non-quote cash balances (base assets) are valued at no mark; ignore to stay conservative.
        return total
