"""Order management: risk gate, idempotent submission, fills, and UNKNOWN resolution."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Optional

from ..connectors.base import ExchangeConnector
from ..core import (
    Fill, Order, OrderAck, OrderIntent, OrderState, OrderType, ZERO, new_id, utcnow,
)
from ..risk.engine import RiskContext, RiskDecision, RiskEngine
from ..security.audit import AuditLog


class OrderManager:
    """All order flow passes through here.

    - Every intent is evaluated by the risk engine first.
    - Client order ids are unique and idempotent.
    - A timeout or lost ack becomes UNKNOWN and is resolved by querying the
      venue, never by blind resubmission.
    - Fill events are de-duplicated by cumulative filled quantity.
    """

    def __init__(self, risk_engine: RiskEngine, connector: ExchangeConnector,
                 audit: Optional[AuditLog] = None) -> None:
        self.risk = risk_engine
        self.connector = connector
        self.audit = audit
        self.orders: dict[str, Order] = {}
        self._fees_paid: dict[str, Decimal] = {}
        self._last_decision: dict[str, RiskDecision] = {}
        self.reject_counts: dict[str, int] = {}

    # -- submission --------------------------------------------------------
    def submit(self, intent: OrderIntent, ctx: RiskContext,
               client_order_id: Optional[str] = None) -> tuple[Order, list[Fill]]:
        if client_order_id and client_order_id in self.orders:
            # Idempotent: return the existing order, never duplicate it.
            return self.orders[client_order_id], []

        coid = client_order_id or new_id("ord")
        order = Order(client_order_id=coid, intent=intent)
        self.orders[coid] = order

        decision = self.risk.evaluate(intent, ctx)
        self._last_decision[coid] = decision
        order.risk_check_id = decision.check_id
        self._audit("risk_decision", {
            "client_order_id": coid, "approved": decision.approved,
            "reason": decision.reason.value, "message": decision.message,
            "symbol": intent.symbol, "side": intent.side.value, "qty": str(intent.qty),
            "shadow_breach": decision.shadow_breach,
        })
        if not decision.approved:
            order.transition(OrderState.REJECTED, decision.reason.value)
            order.reject_reason = decision.reason.value
            self.reject_counts[decision.reason.value] = (
                self.reject_counts.get(decision.reason.value, 0) + 1
            )
            return order, []

        order.transition(OrderState.RISK_APPROVED, "risk ok")
        order.transition(OrderState.SUBMITTED, "sent to venue")

        result = self.connector.submit_order(
            client_order_id=coid, symbol=intent.symbol, side=intent.side.value,
            qty=intent.qty, order_type=intent.order_type, price=intent.price,
            time_in_force=intent.time_in_force, post_only=intent.post_only,
        )
        self._audit("order_submitted", {
            "client_order_id": coid, "ack": result.ack.value, "error": result.error,
        })
        if result.ack == OrderAck.ACK:
            order.venue_order_id = result.venue_order_id
            order.transition(OrderState.ACKNOWLEDGED, "venue ack")
            fills = self.sync(coid)
            return order, fills
        if result.ack == OrderAck.UNKNOWN:
            # Outcome unknown: do not retry. Caller must call resolve_unknown().
            order.transition(OrderState.UNKNOWN, result.error or "timeout")
            return order, []
        order.reject_reason = result.error or "venue rejected"
        order.transition(OrderState.REJECTED, order.reject_reason)
        return order, []

    # -- sync / fills ------------------------------------------------------
    def sync(self, client_order_id: str) -> list[Fill]:
        """Pull venue state and turn new cumulative fills into Fill events."""
        order = self.orders.get(client_order_id)
        if order is None:
            return []
        vstate = self.connector.get_order(client_order_id)
        if vstate is None:
            return []
        if vstate.venue_order_id and not order.venue_order_id:
            order.venue_order_id = vstate.venue_order_id
        fills: list[Fill] = []

        delta = vstate.filled_qty - order.filled_qty
        fee_delta = vstate.fee_paid - self._fees_paid.get(client_order_id, ZERO)
        if delta > ZERO and vstate.avg_price > ZERO:
            price = vstate.avg_price
            order.filled_qty = vstate.filled_qty
            order.avg_fill_price = vstate.avg_price
            self._fees_paid[client_order_id] = vstate.fee_paid
            order.filled_qty = vstate.filled_qty
            fill = Fill(
                client_order_id=client_order_id, symbol=order.symbol, side=order.side,
                qty=delta, price=price, fee=max(fee_delta, ZERO), ts=utcnow(),
                venue=self.connector.venue,
                liquidity="maker" if order.intent.order_type == OrderType.LIMIT else "taker",
            )
            fills.append(fill)
            self._audit("fill", {
                "client_order_id": client_order_id, "symbol": fill.symbol,
                "side": fill.side.value, "qty": str(fill.qty), "price": str(fill.price),
                "fee": str(fill.fee),
            })

        if vstate.state == OrderState.REJECTED and order.filled_qty == ZERO:
            if order.state not in (OrderState.REJECTED,):
                order.reject_reason = order.reject_reason or "venue rejected"
                order.transition(OrderState.REJECTED, "venue rejected")
            return fills
        if order.is_terminal:
            return fills

        target = vstate.state
        if order.filled_qty >= order.intent.qty and order.intent.qty > ZERO:
            target = OrderState.FILLED
        elif order.filled_qty > ZERO and target in (OrderState.ACKNOWLEDGED, OrderState.SUBMITTED,
                                                     OrderState.UNKNOWN):
            target = OrderState.PARTIALLY_FILLED
        if target == OrderState.CANCELED and order.filled_qty > ZERO:
            # Partially filled then canceled.
            pass
        if target != order.state:
            if target in (OrderState.ACKNOWLEDGED, OrderState.PARTIALLY_FILLED,
                          OrderState.FILLED, OrderState.CANCELED, OrderState.REJECTED):
                order.transition(target, "venue state sync")
        return fills

    def resolve_unknown(self, client_order_id: str) -> Order:
        """Query the venue for an UNKNOWN order. Never resubmits."""
        order = self.orders[client_order_id]
        if order.state != OrderState.UNKNOWN:
            return order
        vstate = self.connector.get_order(client_order_id)
        if vstate is None:
            return order  # still unknown; keep blocking and alert
        self.sync(client_order_id)
        return order

    def cancel(self, client_order_id: str) -> bool:
        order = self.orders.get(client_order_id)
        if order is None or order.is_terminal:
            return False
        ok = self.connector.cancel_order(client_order_id, order.venue_order_id)
        self.sync(client_order_id)
        self._audit("order_cancel", {"client_order_id": client_order_id, "ok": ok})
        return ok

    def last_decision(self, client_order_id: str) -> Optional[RiskDecision]:
        return self._last_decision.get(client_order_id)

    def open_orders(self) -> list[Order]:
        return [
            o for o in self.orders.values()
            if o.state in (OrderState.CREATED, OrderState.RISK_APPROVED, OrderState.SUBMITTED,
                           OrderState.ACKNOWLEDGED, OrderState.PARTIALLY_FILLED, OrderState.UNKNOWN)
        ]

    def unknown_orders(self) -> list[Order]:
        return [o for o in self.orders.values() if o.state == OrderState.UNKNOWN]

    def open_notional(self, prices: dict[str, Decimal]) -> Decimal:
        total = ZERO
        for o in self.open_orders():
            px = o.intent.price if o.intent.price is not None else prices.get(o.symbol, ZERO)
            total += o.remaining_qty * px
        return total

    def orders_in_last_minute(self, now: datetime) -> int:
        count = 0
        for o in self.orders.values():
            if o.created_at and (now - o.created_at).total_seconds() <= 60 and (now - o.created_at).total_seconds() >= 0:
                count += 1
        return count

    def _audit(self, event_type: str, payload: dict) -> None:
        if self.audit is not None:
            self.audit.record(event_type, payload)
