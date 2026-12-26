"""Real market data loader, ccxt adapter behaviour, and adapter verification."""

from __future__ import annotations

import sys
import types
from datetime import datetime, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from breezy_bot.api.app import build_app
from breezy_bot.api.auth import UserAccount
from breezy_bot.connectors.ccxt_adapter import CcxtConnector
from breezy_bot.connectors.verify import verify_adapter
from breezy_bot.core import OrderAck, OrderState, OrderType
from breezy_bot.marketdata_live import fetch_ohlcv_candles

MASTER = "test-master-key-0123456789abcdef"
SECRET = "test-api-secret-0123456789abcdef"


def _fake_ccxt(monkeypatch, rows):
    """Install a tiny fake ccxt module that returns the given OHLCV rows."""
    calls = []

    class FakeExchange:
        has = {"fetchOHLCV": True}
        markets = {"BTC/USDT": {"symbol": "BTC/USDT"}}
        id = "fake"

        def __init__(self, config):
            self.config = config

        def load_markets(self):
            return self.markets

        def parse_timeframe(self, tf):
            return {"1h": 3600, "1d": 86400}[tf]

        def milliseconds(self):
            return rows[-1][0] + 3600 * 1000

        def fetch_ohlcv(self, symbol, timeframe, since=None, limit=None):
            calls.append((symbol, timeframe, since, limit))
            batch = [r for r in rows if since is None or r[0] >= since]
            return batch[: limit or 1000]

    mod = types.ModuleType("ccxt")
    mod.exchanges = ["fake"]
    mod.__version__ = "test"
    mod.fake = FakeExchange
    monkeypatch.setitem(sys.modules, "ccxt", mod)
    return calls


def test_fetch_ohlcv_candles_converts_and_paginates(monkeypatch):
    base = int(datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
    rows = [[base + i * 3600 * 1000, 100 + i, 101 + i, 99 + i, 100.5 + i, 10 + i]
            for i in range(6)]
    calls = _fake_ccxt(monkeypatch, rows)
    candles = fetch_ohlcv_candles("BTC/USDT", "1h", 4, venue="fake")
    assert len(candles) == 4
    assert candles[-1].close == Decimal("105.5")
    assert candles[0].ts == datetime(2026, 1, 1, 2, tzinfo=timezone.utc)
    assert candles[0].symbol == "BTC/USDT"
    assert calls and calls[0][0] == "BTC/USDT"


def test_fetch_ohlcv_rejects_bad_inputs(monkeypatch):
    _fake_ccxt(monkeypatch, [[0, 1, 1, 1, 1, 1]])
    with pytest.raises(ValueError):
        fetch_ohlcv_candles("BTC/USDT", "3h", 10, venue="fake")
    with pytest.raises(ValueError):
        fetch_ohlcv_candles("DOGE/USDT", "1h", 10, venue="fake")
    with pytest.raises(ValueError):
        fetch_ohlcv_candles("BTC/USDT", "1h", 10, venue="not-a-venue")


class _FakeClient:
    def __init__(self):
        self.created = []
        self.cancelled = []
        self.orders = {}
        self.fail_create = None

    def create_order(self, symbol, otype, side, amount, price, params):
        if self.fail_create:
            raise self.fail_create
        self.created.append((symbol, otype, side, amount, price, params))
        order = {"id": "V-1", "status": "open", "filled": 0, "average": None, "fee": None}
        self.orders["V-1"] = order
        return order

    def fetch_order(self, oid, symbol=None):
        return self.orders.get(oid)

    def cancel_order(self, oid, symbol=None):
        self.cancelled.append((oid, symbol))
        self.orders[oid]["status"] = "canceled"


def _connected_connector():
    conn = CcxtConnector("okx", "key", "secret", sandbox=True)
    conn._client = _FakeClient()
    conn._connected = True
    return conn


def test_ccxt_connector_order_lifecycle_and_symbol_tracking():
    conn = _connected_connector()
    res = conn.submit_order("cid-1", "BTC/USDT", "buy", Decimal("0.01"),
                            OrderType.LIMIT, Decimal("40000"), post_only=True)
    assert res.ack == OrderAck.ACK and res.venue_order_id == "V-1"
    # Venue client-order-id param is chosen per venue (okx uses clOrdId).
    assert conn._client.created[0][5]["clOrdId"] == "cid-1"
    assert conn._client.created[0][5]["postOnly"] is True
    state = conn.get_order("cid-1")
    assert state is not None and state.state == OrderState.ACKNOWLEDGED
    assert conn.cancel_order("cid-1", "V-1") is True
    # Cancel was sent with the venue order id AND the symbol (ccxt requires both).
    assert conn._client.cancelled == [("V-1", "BTC/USDT")]
    assert conn.get_order("cid-1").state == OrderState.CANCELED


def test_ccxt_connector_network_error_is_unknown_not_reject():
    conn = _connected_connector()
    conn._client.fail_create = type("RequestTimeout", (Exception,), {})("boom secret-key")
    res = conn.submit_order("cid-2", "BTC/USDT", "buy", Decimal("0.01"),
                            OrderType.MARKET, None)
    assert res.ack == OrderAck.UNKNOWN
    assert res.error == "RequestTimeout"
    assert "secret-key" not in (res.error or "")


def test_ccxt_connector_repr_hides_keys():
    conn = CcxtConnector("okx", "my-api-key", "my-api-secret", sandbox=True)
    text = repr(conn)
    assert "my-api-key" not in text and "my-api-secret" not in text


def test_verify_adapter_refuses_live_orders_without_flag(monkeypatch):
    _fake_ccxt(monkeypatch, [[0, 1, 1, 1, 1, 1]])
    rep = verify_adapter("fake", "BTC/USDT", sandbox=False, api_key="k", api_secret="s")
    assert not rep.ok
    assert any(c.name == "safety" and not c.passed for c in rep.checks)


def test_verify_adapter_public_only_without_keys(monkeypatch):
    class FakeConnector:
        def __init__(self, *a, **k):
            pass

        def connect(self):
            pass

        def get_last_price(self, symbol):
            return Decimal("50000")

        def close(self):
            pass

    import breezy_bot.connectors.verify as verify_mod
    _fake_ccxt(monkeypatch, [[0, 1, 1, 1, 1, 1]])
    monkeypatch.setattr(verify_mod, "CcxtConnector", FakeConnector)
    rep = verify_adapter("fake", "BTC/USDT", sandbox=False, api_key="", api_secret="")
    assert rep.ok and not rep.order_cycle_tested
    assert any("SKIPPED" in c.detail for c in rep.checks)


@pytest.fixture
def api_client(tmp_path):
    users = [UserAccount.create("alice", "t1", "admin", "password123")]
    app = build_app(master_key=MASTER, api_secret=SECRET, users=users,
                    data_dir=str(tmp_path / "data"))
    return TestClient(app)


def test_dashboard_page_is_served(api_client):
    r = api_client.get("/")
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]
    assert "Breezy Trading Bot" in r.text
    assert "equity-chart" in r.text
    assert r.headers["x-frame-options"] == "DENY"


def test_backtest_endpoint_live_source_returns_curve(api_client, monkeypatch):
    import breezy_bot.api.app as app_mod
    from breezy_bot.marketdata import synthetic_candles

    called = {}

    def fake_fetch(symbol, interval, bars, venue):
        called.update(symbol=symbol, interval=interval, bars=bars, venue=venue)
        return synthetic_candles(symbol=symbol, n=bars, seed=3)

    monkeypatch.setattr(app_mod, "fetch_ohlcv_candles", fake_fetch)
    token = api_client.post("/api/v1/auth/login",
                            json={"username": "alice", "password": "password123"}).json()["access_token"]
    r = api_client.post("/api/v1/backtests", headers={"Authorization": f"Bearer {token}"},
                        json={"strategy": "vol_trend", "source": "live", "venue": "kraken",
                              "symbol": "BTC/USDT", "bars": 320, "interval": "1h"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["simulated"] is False
    assert body["venue"] == "kraken"
    assert called == {"symbol": "BTC/USDT", "interval": "1h", "bars": 320, "venue": "kraken"}
    assert len(body["equity_curve"]) >= 2
    assert "sharpe" in body["metrics"] and "max_drawdown" in body["metrics"]
    assert body["data_hash"]
