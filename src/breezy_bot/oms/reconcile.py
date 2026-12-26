"""Reconciliation: compare local state with venue state. Any unexplained drift halts trading."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Optional

from ..connectors.base import ExchangeConnector
from ..core import ZERO, utcnow
from .order_manager import OrderManager


@dataclass
class ReconciliationReport:
    ok: bool
    checked_at: datetime
    position_diffs: dict[str, tuple[Decimal, Decimal]] = field(default_factory=dict)
    open_order_diffs: list[str] = field(default_factory=list)
    message: str = ""


class Reconciler:
    def __init__(self, order_manager: OrderManager, connector: ExchangeConnector) -> None:
        self.oms = order_manager
        self.connector = connector

    def reconcile(self, local_positions: dict[str, Decimal],
                  now: Optional[datetime] = None) -> ReconciliationReport:
        now = now or utcnow()
        venue_positions = self.connector.get_positions()
        diffs: dict[str, tuple[Decimal, Decimal]] = {}
        for sym in set(local_positions) | set(venue_positions):
            local = local_positions.get(sym, ZERO)
            remote = venue_positions.get(sym, ZERO)
            if local != remote:
                diffs[sym] = (local, remote)

        open_diffs: list[str] = []
        for order in self.oms.open_orders():
            vstate = self.connector.get_order(order.client_order_id)
            if vstate is None:
                open_diffs.append(f"{order.client_order_id}: missing at venue")
            elif vstate.state.is_terminal and order.state != vstate.state:
                open_diffs.append(
                    f"{order.client_order_id}: local {order.state.value}, venue {vstate.state.value}"
                )

        ok = not diffs and not open_diffs
        message = "reconciled" if ok else "drift detected: halt new orders and review"
        return ReconciliationReport(ok=ok, checked_at=now, position_diffs=diffs,
                                    open_order_diffs=open_diffs, message=message)
