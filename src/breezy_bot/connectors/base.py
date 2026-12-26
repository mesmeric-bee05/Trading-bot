"""Abstract exchange connector. Strategy code never imports a venue SDK."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from decimal import Decimal
from typing import Optional

from ..core import OrderAck, OrderState, OrderType, TimeInForce, ZERO


@dataclass
class ConnectorOrderResult:
    ack: OrderAck
    venue_order_id: Optional[str] = None
    error: Optional[str] = None


@dataclass
class VenueOrderState:
    client_order_id: str
    state: OrderState
    filled_qty: Decimal = ZERO
    avg_price: Decimal = ZERO
    venue_order_id: Optional[str] = None
    fee_paid: Decimal = ZERO


class ExchangeConnector(ABC):
    """Every venue adapter implements this interface.

    Contract:
    - ``submit_order`` is idempotent by ``client_order_id``.
    - A timeout or lost acknowledgement returns ack ``UNKNOWN``; the caller must
      query with ``get_order`` before any retry.
    - Secrets never appear in return values, logs, or exceptions.
    """

    venue: str = "abstract"

    @abstractmethod
    def connect(self) -> None: ...

    @abstractmethod
    def close(self) -> None: ...

    @abstractmethod
    def submit_order(
        self,
        client_order_id: str,
        symbol: str,
        side: str,
        qty: Decimal,
        order_type: OrderType,
        price: Optional[Decimal],
        time_in_force: TimeInForce = TimeInForce.GTC,
        post_only: bool = False,
    ) -> ConnectorOrderResult: ...

    @abstractmethod
    def cancel_order(self, client_order_id: str, venue_order_id: Optional[str] = None) -> bool: ...

    @abstractmethod
    def get_order(self, client_order_id: str) -> Optional[VenueOrderState]: ...

    @abstractmethod
    def get_last_price(self, symbol: str) -> Optional[Decimal]: ...

    @abstractmethod
    def get_balances(self) -> dict[str, Decimal]: ...

    @abstractmethod
    def get_positions(self) -> dict[str, Decimal]: ...

    def is_healthy(self) -> bool:
        return True
