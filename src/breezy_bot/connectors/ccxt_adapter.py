"""Live venue adapter built on ccxt (optional dependency).

STATUS: scaffolding. This adapter has NOT been verified against a live venue
or testnet by the project test suite. Before live use you must:
1. Check the venue's current official API docs and pin a tested ccxt version.
2. Run every flow on the venue testnet (order, cancel, partial fill, timeout).
3. Confirm the API key permissions with the venue's own permission endpoint
   or dashboard and pass only those permissions to validate_key_permissions().

Keys are read from the provided SecretBox (never from logs or plain config).
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Optional

from ..core import OrderAck, OrderState, OrderType, TimeInForce, ZERO, dec
from .base import ConnectorOrderResult, ExchangeConnector, VenueOrderState


class CcxtConnector(ExchangeConnector):
    def __init__(self, venue: str, api_key: str, api_secret: str, password: Optional[str] = None,
                 sandbox: bool = True, market_type: str = "spot") -> None:
        self.venue = venue
        self._api_key = api_key
        self._api_secret = api_secret
        self._password = password
        self._sandbox = sandbox
        self._market_type = market_type
        self._client: Any = None
        self._connected = False

    def __repr__(self) -> str:  # never expose secrets in repr
        return f"CcxtConnector(venue={self.venue!r}, sandbox={self._sandbox!r})"

    def connect(self) -> None:
        try:
            import ccxt  # type: ignore[import-not-found]
        except ImportError as exc:  # pragma: no cover - optional dependency
            raise RuntimeError("ccxt is not installed; install the 'live' extra") from exc
        if self.venue not in ccxt.exchanges:
            raise ValueError(f"unknown ccxt venue: {self.venue}")
        cls = getattr(ccxt, self.venue)
        self._client = cls({
            "apiKey": self._api_key,
            "secret": self._api_secret,
            "password": self._password or "",
            "enableRateLimit": True,
            "options": {"defaultType": self._market_type},
        })
        if self._sandbox:
            self._client.set_sandbox_mode(True)
        self._client.load_markets()
        self._connected = True

    def close(self) -> None:
        self._connected = False

    def is_healthy(self) -> bool:
        return self._connected

    def submit_order(self, client_order_id, symbol, side, qty, order_type, price,
                     time_in_force=TimeInForce.GTC, post_only=False) -> ConnectorOrderResult:
        if not self._connected:
            return ConnectorOrderResult(OrderAck.REJECT, error="not connected")
        params = {"clientOrderId": client_order_id}
        if post_only:
            params["postOnly"] = True
        try:
            resp = self._client.create_order(
                symbol, order_type.value.lower(), side.lower(), float(qty),
                float(price) if price is not None else None, params,
            )
            return ConnectorOrderResult(OrderAck.ACK, venue_order_id=str(resp.get("id", "")))
        except Exception as exc:  # noqa: BLE001 - classify network vs venue errors
            name = type(exc).__name__.lower()
            if "network" in name or "timeout" in name or "requesttimeout" in name:
                return ConnectorOrderResult(OrderAck.UNKNOWN, error=type(exc).__name__)
            # Never include the exception text if it could contain request headers.
            return ConnectorOrderResult(OrderAck.REJECT, error=f"venue rejected: {type(exc).__name__}")

    def cancel_order(self, client_order_id: str, venue_order_id: Optional[str] = None) -> bool:
        if not self._connected or venue_order_id is None:
            return False
        try:
            self._client.cancel_order(venue_order_id)
            return True
        except Exception:  # noqa: BLE001
            return False

    def get_order(self, client_order_id: str) -> Optional[VenueOrderState]:
        if not self._connected:
            return None
        try:
            raw = self._client.fetch_order(None, None, params={"clientOrderId": client_order_id})
        except Exception:  # noqa: BLE001
            return None
        mapping = {
            "open": OrderState.ACKNOWLEDGED, "closed": OrderState.FILLED,
            "canceled": OrderState.CANCELED, "rejected": OrderState.REJECTED,
            "expired": OrderState.CANCELED,
        }
        state = mapping.get(str(raw.get("status", "")).lower(), OrderState.UNKNOWN)
        return VenueOrderState(
            client_order_id=client_order_id, state=state,
            filled_qty=dec(raw.get("filled") or 0), avg_price=dec(raw.get("average") or 0),
            venue_order_id=str(raw.get("id")) if raw.get("id") else None,
        )

    def get_last_price(self, symbol: str) -> Optional[Decimal]:
        if not self._connected:
            return None
        try:
            return dec(self._client.fetch_ticker(symbol)["last"])
        except Exception:  # noqa: BLE001
            return None

    def get_balances(self) -> dict[str, Decimal]:
        if not self._connected:
            return {}
        try:
            bal = self._client.fetch_balance()
            out: dict[str, Decimal] = {}
            for asset, amount in (bal.get("total") or {}).items():
                if amount:
                    out[asset] = dec(amount)
            return out
        except Exception:  # noqa: BLE001
            return {}

    def get_positions(self) -> dict[str, Decimal]:
        return {}  # spot only: positions are derived from balances
