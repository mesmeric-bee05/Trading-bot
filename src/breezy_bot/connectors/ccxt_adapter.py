"""Live venue adapter built on ccxt.

STATUS: public market-data paths are verified against real venues (see
`breezy verify-adapter`). The order lifecycle (submit / query / cancel) is
implemented and unit-tested against a fake client, and can be verified on a
venue testnet by supplying testnet keys. It has NOT been run with real funds.

Before live use you must:
1. Check the venue's current official API docs and pin a tested ccxt version.
2. Run every flow on the venue testnet (order, cancel, partial fill, timeout):
   ``breezy verify-adapter --venue okx --sandbox`` with testnet keys in
   BREEZY_TESTNET_API_KEY / BREEZY_TESTNET_API_SECRET.
3. Confirm the API key permissions in the venue dashboard and pass only those
   permissions to validate_key_permissions().

Keys are held only in memory and never appear in logs or repr().
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Optional

from ..core import OrderAck, OrderState, OrderType, TimeInForce, ZERO, dec
from .base import ConnectorOrderResult, ExchangeConnector, VenueOrderState

# ccxt accepts a unified clientOrderId on most venues; a few need the venue key.
_CLIENT_ID_PARAM: dict[str, str] = {
    "binance": "newClientOrderId",
    "bybit": "orderLinkId",
    "okx": "clOrdId",
    "kraken": "cl_ord_id",
    "coinbase": "client_order_id",
}

_STATUS_MAP: dict[str, OrderState] = {
    "open": OrderState.ACKNOWLEDGED,
    "new": OrderState.ACKNOWLEDGED,
    "live": OrderState.ACKNOWLEDGED,
    "partially_filled": OrderState.PARTIALLY_FILLED,
    "closed": OrderState.FILLED,
    "filled": OrderState.FILLED,
    "canceled": OrderState.CANCELED,
    "cancelled": OrderState.CANCELED,
    "expired": OrderState.CANCELED,
    "rejected": OrderState.REJECTED,
}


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
        # Order lookup needs the symbol on most venues. Kept in memory only.
        self._order_symbol: dict[str, str] = {}
        self._order_id: dict[str, str] = {}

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
            "timeout": 15000,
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
        params: dict[str, Any] = {
            _CLIENT_ID_PARAM.get(self.venue, "clientOrderId"): client_order_id,
        }
        if post_only:
            params["postOnly"] = True
        if order_type == OrderType.LIMIT and time_in_force == TimeInForce.IOC:
            params["timeInForce"] = "IOC"
        try:
            resp = self._client.create_order(
                symbol, order_type.value.lower(), side.lower(), float(qty),
                float(price) if price is not None else None, params,
            )
            venue_id = str(resp.get("id", "")) or None
            self._order_symbol[client_order_id] = symbol
            if venue_id:
                self._order_id[client_order_id] = venue_id
            return ConnectorOrderResult(OrderAck.ACK, venue_order_id=venue_id)
        except Exception as exc:  # noqa: BLE001 - classify network vs venue errors
            name = type(exc).__name__.lower()
            if "network" in name or "timeout" in name or "requesttimeout" in name:
                return ConnectorOrderResult(OrderAck.UNKNOWN, error=type(exc).__name__)
            # Never include the exception text if it could contain request headers.
            return ConnectorOrderResult(OrderAck.REJECT, error=f"venue rejected: {type(exc).__name__}")

    def _resolve_symbol(self, client_order_id: str) -> Optional[str]:
        symbol = self._order_symbol.get(client_order_id)
        if symbol:
            return symbol
        if len(self._order_symbol) == 1:
            return next(iter(self._order_symbol.values()))
        return None

    def cancel_order(self, client_order_id: str, venue_order_id: Optional[str] = None) -> bool:
        if not self._connected:
            return False
        symbol = self._resolve_symbol(client_order_id)
        vid = venue_order_id or self._order_id.get(client_order_id)
        if vid is None:
            state = self.get_order(client_order_id)
            vid = state.venue_order_id if state else None
        if vid is None or symbol is None:
            return False
        try:
            self._client.cancel_order(vid, symbol)
            return True
        except Exception:  # noqa: BLE001
            return False

    def get_order(self, client_order_id: str) -> Optional[VenueOrderState]:
        if not self._connected:
            return None
        symbol = self._resolve_symbol(client_order_id)
        vid = self._order_id.get(client_order_id)
        raw: Optional[dict[str, Any]] = None
        try:
            if vid is not None and symbol is not None:
                raw = self._client.fetch_order(vid, symbol)
            elif symbol is not None:
                # Some venues accept the client order id as the order id.
                raw = self._client.fetch_order(client_order_id, symbol)
        except Exception:  # noqa: BLE001
            raw = None
        if raw is None:
            return None
        state = _STATUS_MAP.get(str(raw.get("status", "")).lower(), OrderState.UNKNOWN)
        filled = dec(raw.get("filled") or 0)
        if raw.get("status") is None and filled > ZERO:
            state = OrderState.PARTIALLY_FILLED
        fee = ZERO
        fee_info = raw.get("fee") or {}
        if isinstance(fee_info, dict) and fee_info.get("cost"):
            fee = dec(fee_info["cost"])
        venue_id = raw.get("id")
        if venue_id:
            self._order_id[client_order_id] = str(venue_id)
        return VenueOrderState(
            client_order_id=client_order_id, state=state,
            filled_qty=filled, avg_price=dec(raw.get("average") or 0),
            venue_order_id=str(venue_id) if venue_id else None,
            fee_paid=fee,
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
