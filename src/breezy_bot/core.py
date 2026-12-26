"""Core domain types: money, time, orders, fills, candles, and stable errors.

Rules for the whole code base:
- Money is ``Decimal``. Never ``float`` for quantities, prices, or balances.
- Time is timezone-aware UTC ``datetime``.
- Every order carries a unique client order id (idempotency key).
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import ROUND_DOWN, Decimal
from enum import Enum
from typing import Any, Optional


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------
def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def ensure_utc(ts: datetime) -> datetime:
    if ts.tzinfo is None:
        raise ValueError("naive datetime is not allowed; use timezone-aware UTC")
    return ts.astimezone(timezone.utc)


def dec(value: Any) -> Decimal:
    """Convert to Decimal through str() so floats do not leak binary noise."""
    if isinstance(value, Decimal):
        return value
    if isinstance(value, bool):
        raise TypeError("bool is not a number")
    if isinstance(value, float):
        return Decimal(repr(value))
    return Decimal(str(value))


ZERO = Decimal("0")


def floor_to_step(value: Decimal, step: Decimal) -> Decimal:
    if step <= ZERO:
        raise ValueError("step must be positive")
    return (value / step).to_integral_value(rounding=ROUND_DOWN) * step


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:20]}"


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)


def sha256_hex(data: str | bytes) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


# --------------------------------------------------------------------------
# Enums
# --------------------------------------------------------------------------
class Side(str, Enum):
    BUY = "BUY"
    SELL = "SELL"

    @property
    def sign(self) -> int:
        return 1 if self == Side.BUY else -1

    def opposite(self) -> "Side":
        return Side.SELL if self == Side.BUY else Side.BUY


class OrderType(str, Enum):
    MARKET = "MARKET"
    LIMIT = "LIMIT"


class TimeInForce(str, Enum):
    GTC = "GTC"
    IOC = "IOC"
    FOK = "FOK"


class OrderState(str, Enum):
    CREATED = "CREATED"
    RISK_APPROVED = "RISK_APPROVED"
    SUBMITTED = "SUBMITTED"
    ACKNOWLEDGED = "ACKNOWLEDGED"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    FILLED = "FILLED"
    CANCELED = "CANCELED"
    REJECTED = "REJECTED"
    UNKNOWN = "UNKNOWN"  # timeout or lost ack; must be queried, never retried blindly

    @property
    def is_terminal(self) -> bool:
        return self in {OrderState.FILLED, OrderState.CANCELED, OrderState.REJECTED}


# Legal order state transitions. Anything else is a bug and raises.
ALLOWED_TRANSITIONS: dict[OrderState, set[OrderState]] = {
    OrderState.CREATED: {OrderState.RISK_APPROVED, OrderState.REJECTED, OrderState.CANCELED},
    OrderState.RISK_APPROVED: {OrderState.SUBMITTED, OrderState.REJECTED, OrderState.CANCELED},
    OrderState.SUBMITTED: {
        OrderState.ACKNOWLEDGED, OrderState.PARTIALLY_FILLED, OrderState.FILLED,
        OrderState.REJECTED, OrderState.UNKNOWN, OrderState.CANCELED,
    },
    OrderState.ACKNOWLEDGED: {
        OrderState.PARTIALLY_FILLED, OrderState.FILLED, OrderState.CANCELED,
        OrderState.UNKNOWN, OrderState.REJECTED,
    },
    OrderState.PARTIALLY_FILLED: {
        OrderState.PARTIALLY_FILLED, OrderState.FILLED, OrderState.CANCELED, OrderState.UNKNOWN,
    },
    OrderState.UNKNOWN: {
        OrderState.ACKNOWLEDGED, OrderState.PARTIALLY_FILLED, OrderState.FILLED,
        OrderState.CANCELED, OrderState.REJECTED, OrderState.UNKNOWN,
    },
    OrderState.FILLED: set(),
    OrderState.CANCELED: set(),
    OrderState.REJECTED: set(),
}


class IllegalStateTransition(RuntimeError):
    pass


# --------------------------------------------------------------------------
# Market data
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class Candle:
    symbol: str
    ts: datetime          # open time, UTC
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal

    def __post_init__(self) -> None:
        ensure_utc(self.ts)
        if self.high < max(self.open, self.close) or self.low > min(self.open, self.close):
            raise ValueError(f"invalid OHLC on {self.symbol} at {self.ts}")
        if self.high < self.low or self.volume < ZERO:
            raise ValueError(f"invalid candle on {self.symbol} at {self.ts}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol, "ts": self.ts.isoformat(), "open": str(self.open),
            "high": str(self.high), "low": str(self.low), "close": str(self.close),
            "volume": str(self.volume),
        }


@dataclass(frozen=True)
class Quote:
    symbol: str
    ts: datetime
    bid: Decimal
    ask: Decimal
    bid_size: Decimal = ZERO
    ask_size: Decimal = ZERO

    def __post_init__(self) -> None:
        ensure_utc(self.ts)
        if self.bid <= ZERO or self.ask <= ZERO or self.ask < self.bid:
            raise ValueError(f"invalid quote on {self.symbol}: bid={self.bid} ask={self.ask}")

    @property
    def mid(self) -> Decimal:
        return (self.bid + self.ask) / 2

    @property
    def spread(self) -> Decimal:
        return self.ask - self.bid

    @property
    def spread_bps(self) -> Decimal:
        return self.spread / self.mid * Decimal(10_000)


# --------------------------------------------------------------------------
# Order intent, order, fill
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class OrderIntent:
    """What a strategy asks for. It is never an exchange instruction by itself."""

    symbol: str
    side: Side
    qty: Decimal
    order_type: OrderType = OrderType.MARKET
    price: Optional[Decimal] = None
    time_in_force: TimeInForce = TimeInForce.GTC
    post_only: bool = False
    reason: str = ""
    strategy_id: str = "unknown"
    venue: str = "paper"
    reduce_only: bool = False
    expiry: Optional[datetime] = None  # intent expiry, UTC

    def __post_init__(self) -> None:
        object.__setattr__(self, "qty", dec(self.qty))
        if self.price is not None:
            object.__setattr__(self, "price", dec(self.price))
        if self.qty <= ZERO:
            raise ValueError("quantity must be positive")
        if self.order_type == OrderType.LIMIT and (self.price is None or self.price <= ZERO):
            raise ValueError("limit order requires a positive price")
        if self.expiry is not None:
            ensure_utc(self.expiry)


@dataclass
class Order:
    client_order_id: str
    intent: OrderIntent
    state: OrderState = OrderState.CREATED
    venue_order_id: Optional[str] = None
    filled_qty: Decimal = ZERO
    avg_fill_price: Decimal = ZERO
    risk_check_id: Optional[str] = None
    created_at: datetime = field(default_factory=utcnow)
    updated_at: datetime = field(default_factory=utcnow)
    version: int = 0
    reject_reason: Optional[str] = None
    history: list[tuple[str, str]] = field(default_factory=list)

    def transition(self, new_state: OrderState, detail: str = "") -> None:
        if new_state not in ALLOWED_TRANSITIONS[self.state]:
            raise IllegalStateTransition(f"{self.client_order_id}: {self.state} -> {new_state}")
        self.history.append((self.state.value, f"{new_state.value}:{detail}"))
        self.state = new_state
        self.updated_at = utcnow()
        self.version += 1

    @property
    def symbol(self) -> str:
        return self.intent.symbol

    @property
    def side(self) -> Side:
        return self.intent.side

    @property
    def remaining_qty(self) -> Decimal:
        return self.intent.qty - self.filled_qty

    @property
    def is_terminal(self) -> bool:
        return self.state.is_terminal

    def to_dict(self) -> dict[str, Any]:
        return {
            "client_order_id": self.client_order_id, "symbol": self.symbol,
            "side": self.side.value, "state": self.state.value,
            "qty": str(self.intent.qty), "filled_qty": str(self.filled_qty),
            "avg_fill_price": str(self.avg_fill_price), "price": str(self.intent.price),
            "order_type": self.intent.order_type.value, "strategy_id": self.intent.strategy_id,
            "venue": self.intent.venue, "venue_order_id": self.venue_order_id,
            "reject_reason": self.reject_reason,
        }


@dataclass(frozen=True)
class Fill:
    client_order_id: str
    symbol: str
    side: Side
    qty: Decimal
    price: Decimal
    fee: Decimal
    ts: datetime
    venue: str = "paper"
    liquidity: str = "taker"  # "maker" or "taker"

    def __post_init__(self) -> None:
        ensure_utc(self.ts)


class OrderAck(str, Enum):
    ACK = "ACK"
    REJECT = "REJECT"
    UNKNOWN = "UNKNOWN"


@dataclass
class OrderStateError(RuntimeError):
    """Base error for order handling problems."""


# --------------------------------------------------------------------------
# Strategy interface
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class StrategyState:
    """Read-only account view handed to a strategy on each bar."""

    equity: Decimal
    position: Decimal = ZERO
    prices: dict[str, Decimal] = field(default_factory=dict)


class Strategy:
    """Base class for all strategies.

    A strategy receives candles and account state, and emits
    :class:`OrderIntent` objects. It never talks to an exchange directly.
    """

    name: str = "base"
    version: str = "0.1.0"

    def __init__(self, params: Optional[dict[str, Any]] = None) -> None:
        self.params = dict(params or {})

    def on_start(self) -> None:  # pragma: no cover - optional hook
        pass

    def on_bar(self, candle: Candle, state: StrategyState) -> list[OrderIntent]:
        raise NotImplementedError

    def on_fill(self, fill: Fill) -> None:
        pass

    def on_order_rejected(self, intent: OrderIntent, reason: str) -> None:
        pass

    def warmup_bars(self) -> int:
        return 0

    def clone(self, params: Optional[dict[str, Any]] = None) -> "Strategy":
        merged = {**self.params, **(params or {})}
        return type(self)(merged)

    def _P(self, key: str, default: Any) -> Any:
        return self.params.get(key, default)
