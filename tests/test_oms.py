"""Order manager: risk gate, idempotency, UNKNOWN resolution, fills, reconciliation."""

from decimal import Decimal
from typing import Optional

from breezy_bot.config import RiskPolicy
from breezy_bot.connectors.base import (
    ConnectorOrderResult, ExchangeConnector, VenueOrderState,
)
from breezy_bot.connectors.paper import PaperExchange
from breezy_bot.core import OrderAck, OrderIntent, OrderState, OrderType, Side, ZERO
from breezy_bot.oms import OrderManager, Reconciler
from breezy_bot.risk import RiskContext, RiskEngine

from conftest import NOW, buy_intent, make_ctx


def _setup(policy, tmp_path=None, exchange: Optional[PaperExchange] = None):
    ex = exchange or PaperExchange(starting_cash=Decimal("100000"))
    ex.connect()
    ex.update_price("BTC/USDT", Decimal("50000"), NOW)
    engine = RiskEngine(policy)
    return ex, OrderManager(engine, ex)


def test_approved_market_order_fills(policy):
    ex, oms = _setup(policy)
    order, fills = oms.submit(buy_intent("0.01"), make_ctx())
    assert order.state == OrderState.FILLED
    assert len(fills) == 1
    fill = fills[0]
    assert fill.qty == Decimal("0.01")
    assert fill.price > Decimal("50000")  # taker pays spread + slippage
    assert fill.fee > ZERO
    assert ex.get_positions()["BTC/USDT"] == Decimal("0.01")


def test_risk_reject_never_reaches_venue(policy):
    ex, oms = _setup(policy)
    order, fills = oms.submit(buy_intent("0.5"), make_ctx())  # 25,000 > 20,000 limit
    assert order.state == OrderState.REJECTED
    assert order.reject_reason == "MAX_ORDER_NOTIONAL"
    assert fills == []
    assert ex.get_positions() == {}
    assert oms.reject_counts["MAX_ORDER_NOTIONAL"] == 1


def test_idempotent_client_order_id(policy):
    ex, oms = _setup(policy)
    o1, _ = oms.submit(buy_intent("0.01"), make_ctx(), client_order_id="fixed-1")
    o2, fills2 = oms.submit(buy_intent("0.01"), make_ctx(), client_order_id="fixed-1")
    assert o1 is o2
    assert fills2 == []
    assert len(oms.orders) == 1
    assert ex.get_positions()["BTC/USDT"] == Decimal("0.01")


class FlakyConnector(ExchangeConnector):
    """Returns UNKNOWN on submit, then reports the order as filled on query."""

    venue = "flaky"

    def __init__(self):
        self.submit_count = 0
        self.acknowledged = False

    def connect(self):
        pass

    def close(self):
        pass

    def submit_order(self, client_order_id, symbol, side, qty, order_type, price,
                     time_in_force=None, post_only=False):
        self.submit_count += 1
        return ConnectorOrderResult(OrderAck.UNKNOWN, error="timeout")

    def cancel_order(self, client_order_id, venue_order_id=None):
        return False

    def get_order(self, client_order_id):
        if not self.acknowledged:
            return None
        return VenueOrderState(client_order_id=client_order_id, state=OrderState.FILLED,
                               filled_qty=Decimal("0.01"), avg_price=Decimal("50000"),
                               venue_order_id="v-1", fee_paid=Decimal("5"))

    def get_last_price(self, symbol):
        return Decimal("50000")

    def get_balances(self):
        return {}

    def get_positions(self):
        return {"BTC/USDT": Decimal("0.01")} if self.acknowledged else {}


def test_timeout_becomes_unknown_and_never_blind_retries(policy):
    conn = FlakyConnector()
    oms = OrderManager(RiskEngine(policy), conn)
    order, fills = oms.submit(buy_intent("0.01"), make_ctx(), client_order_id="t-1")
    assert order.state == OrderState.UNKNOWN
    assert fills == [] and conn.submit_count == 1

    # Venue still has no record: order stays UNKNOWN, no resubmission.
    oms.resolve_unknown("t-1")
    assert order.state == OrderState.UNKNOWN
    assert conn.submit_count == 1

    # Venue now reports the fill: resolved by query.
    conn.acknowledged = True
    oms.resolve_unknown("t-1")
    assert order.state == OrderState.FILLED
    assert conn.submit_count == 1


def test_duplicate_sync_does_not_duplicate_fills(policy):
    ex, oms = _setup(policy)
    oms.submit(buy_intent("0.01"), make_ctx(), client_order_id="sync-1")
    assert oms.sync("sync-1") == []
    assert oms.sync("sync-1") == []


def test_limit_order_rests_then_fills_as_maker(policy):
    ex, oms = _setup(policy)
    order, fills = oms.submit(buy_intent("0.01", price="49600"), make_ctx(),
                              client_order_id="lim-1")
    assert order.state == OrderState.ACKNOWLEDGED and fills == []
    assert len(oms.open_orders()) == 1
    ex.update_price("BTC/USDT", Decimal("49500"), NOW)  # trades through the bid
    fills = oms.sync("lim-1")
    assert order.state == OrderState.FILLED
    assert len(fills) == 1 and fills[0].liquidity == "maker"
    assert fills[0].price == Decimal("49600")


def test_cancel_resting_order(policy):
    ex, oms = _setup(policy)
    order, _ = oms.submit(buy_intent("0.01", price="49800"), make_ctx(),
                          client_order_id="lim-2")
    assert oms.cancel("lim-2") is True
    assert order.state == OrderState.CANCELED
    assert oms.open_orders() == []


def test_post_only_that_crosses_is_rejected(policy):
    ex, oms = _setup(policy)
    intent = OrderIntent("BTC/USDT", Side.BUY, Decimal("0.01"), OrderType.LIMIT,
                         price=Decimal("50100"), post_only=True, venue="paper",
                         strategy_id="t")
    order, _ = oms.submit(intent, make_ctx())
    assert order.state == OrderState.REJECTED


def test_insufficient_balance_rejected_by_venue(policy):
    ex = PaperExchange(starting_cash=Decimal("10"))
    ex.connect()
    ex.update_price("BTC/USDT", Decimal("50000"), NOW)
    oms = OrderManager(RiskEngine(policy), ex)
    order, _ = oms.submit(buy_intent("0.01"), make_ctx())
    assert order.state == OrderState.REJECTED


def test_reconciler_detects_and_clears_drift(policy):
    ex, oms = _setup(policy)
    oms.submit(buy_intent("0.01"), make_ctx())
    rec = Reconciler(oms, ex)
    report = rec.reconcile({"BTC/USDT": Decimal("0.01")}, now=NOW)
    assert report.ok
    stale = rec.reconcile({"BTC/USDT": Decimal("0.02")}, now=NOW)
    assert not stale.ok and "BTC/USDT" in stale.position_diffs
