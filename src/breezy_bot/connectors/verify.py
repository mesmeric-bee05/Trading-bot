"""Adapter verification: public live checks, plus an optional testnet order cycle.

Run through the CLI:

    breezy verify-adapter --venue okx
    BREEZY_TESTNET_API_KEY=... BREEZY_TESTNET_API_SECRET=... \\
        breezy verify-adapter --venue okx --sandbox

The public checks need no keys. The order cycle (submit -> query -> cancel)
runs only when keys are supplied and always uses a post-only limit order far
from the market so it cannot fill at an unintended price. It never places a
market order and never trades real funds unless you pass mainnet keys, which
the command refuses to do unless --allow-mainnet-orders is set.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Optional

from .ccxt_adapter import CcxtConnector
from ..core import OrderAck, OrderState, OrderType, TimeInForce, dec


@dataclass
class Check:
    name: str
    passed: bool
    detail: str = ""


@dataclass
class VerificationReport:
    venue: str
    sandbox: bool
    symbol: str
    checks: list[Check] = field(default_factory=list)
    order_cycle_tested: bool = False

    @property
    def public_ok(self) -> bool:
        return all(c.passed for c in self.checks if not c.name.startswith("order"))

    @property
    def ok(self) -> bool:
        return all(c.passed for c in self.checks)

    def to_dict(self) -> dict[str, Any]:
        return {
            "venue": self.venue, "sandbox": self.sandbox, "symbol": self.symbol,
            "public_ok": self.public_ok, "ok": self.ok,
            "order_cycle_tested": self.order_cycle_tested,
            "checks": [c.__dict__ for c in self.checks],
        }


def _safe_num(v: Any) -> Decimal:
    return dec(v or 0)


def verify_adapter(
    venue: str = "okx",
    symbol: str = "BTC/USDT",
    *,
    sandbox: bool = False,
    api_key: Optional[str] = None,
    api_secret: Optional[str] = None,
    password: Optional[str] = None,
    allow_mainnet_orders: bool = False,
) -> VerificationReport:
    rep = VerificationReport(venue=venue, sandbox=sandbox, symbol=symbol)
    api_key = api_key if api_key is not None else os.environ.get("BREEZY_TESTNET_API_KEY", "")
    api_secret = api_secret if api_secret is not None else os.environ.get("BREEZY_TESTNET_API_SECRET", "")
    password = password if password is not None else os.environ.get("BREEZY_TESTNET_PASSWORD") or None

    if api_key and not sandbox and not allow_mainnet_orders:
        rep.checks.append(Check(
            "safety", False,
            "keys given without --sandbox; refusing to place orders on a live venue "
            "(pass --allow-mainnet-orders to override)",
        ))
        return rep

    try:
        import ccxt  # type: ignore[import-not-found]
        rep.checks.append(Check("ccxt_available", True, f"ccxt {ccxt.__version__}"))
    except ImportError:
        rep.checks.append(Check("ccxt_available", False,
                                "ccxt is not installed; run: pip install -e '.[live]'"))
        return rep

    conn = CcxtConnector(venue, api_key, api_secret, password=password, sandbox=sandbox)
    try:
        conn.connect()
        rep.checks.append(Check("connect", True,
                                f"connected to {venue}{' sandbox' if sandbox else ' live'}"))
    except Exception as exc:  # noqa: BLE001
        rep.checks.append(Check("connect", False, f"{type(exc).__name__}: {str(exc)[:160]}"))
        return rep

    try:
        last = conn.get_last_price(symbol)
        ok = last is not None and last > 0
        rep.checks.append(Check("public_price", ok,
                                f"last={last}" if ok else "no price returned"))
    except Exception as exc:  # noqa: BLE001
        rep.checks.append(Check("public_price", False, type(exc).__name__))

    if not api_key or not api_secret:
        rep.checks.append(Check(
            "order_cycle", True,
            "SKIPPED: no testnet keys set (BREEZY_TESTNET_API_KEY / BREEZY_TESTNET_API_SECRET). "
            "Public checks only; order submit/query/cancel is NOT verified on this venue.",
        ))
        conn.close()
        return rep

    rep.order_cycle_tested = True
    client = getattr(conn, "_client")
    try:
        balances = conn.get_balances()
        rep.checks.append(Check("private_balance", True,
                                f"{len(balances)} asset balance(s) readable"))
    except Exception as exc:  # noqa: BLE001
        rep.checks.append(Check("private_balance", False, type(exc).__name__))

    # Safe order: post-only limit buy ~10% below market, tiny size.
    last = conn.get_last_price(symbol) or Decimal("0")
    price = dec(client.price_to_precision(symbol, float(last * Decimal("0.90")))) if last > 0 else None
    amount_raw = float(Decimal("25") / price) if price and price > 0 else 0.0
    amount = dec(client.amount_to_precision(symbol, amount_raw)) if amount_raw > 0 else None

    if price is None or amount is None or amount <= 0:
        rep.checks.append(Check("order_submit", False, "could not compute a safe order size"))
        conn.close()
        return rep

    coid = f"breezy-verify-{int(__import__('time').time())}"
    try:
        res = conn.submit_order(coid, symbol, "buy", amount, OrderType.LIMIT, price,
                                TimeInForce.GTC, post_only=True)
        rep.checks.append(Check("order_submit", res.ack in (OrderAck.ACK, OrderAck.UNKNOWN),
                                f"ack={res.ack.value} error={res.error} "
                                f"(post-only buy {amount} @ {price})"))
    except Exception as exc:  # noqa: BLE001
        rep.checks.append(Check("order_submit", False, type(exc).__name__))
        conn.close()
        return rep

    try:
        state = conn.get_order(coid)
        if state is None:
            # Some venues need a short moment before the order is queryable.
            import time
            time.sleep(1.0)
            state = conn.get_order(coid)
        ok = state is not None and state.state in (
            OrderState.ACKNOWLEDGED, OrderState.PARTIALLY_FILLED, OrderState.FILLED)
        rep.checks.append(Check("order_query", ok,
                                f"state={state.state.value if state else 'not found'}"))
    except Exception as exc:  # noqa: BLE001
        rep.checks.append(Check("order_query", False, type(exc).__name__))
        state = None

    try:
        ok = conn.cancel_order(coid, state.venue_order_id if state else None)
        if not ok:
            import time
            time.sleep(1.0)
            ok = conn.cancel_order(coid, state.venue_order_id if state else None)
        rep.checks.append(Check("order_cancel", ok, "cancel accepted" if ok else "cancel failed"))
    except Exception as exc:  # noqa: BLE001
        rep.checks.append(Check("order_cancel", False, type(exc).__name__))

    conn.close()
    return rep
