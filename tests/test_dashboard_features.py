"""Self-service accounts, paper trading, the market scan, broker keys and AI status."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from breezy_bot.api import app as app_module
from breezy_bot.api.app import build_app
from breezy_bot.api.auth import UserAccount, UserStore
from breezy_bot.core import Candle
from breezy_bot.marketdata import candles_to_csv, synthetic_candles

MASTER = "test-master-key-0123456789abcdef"
SECRET = "test-api-secret-0123456789abcdef"
STRONG = "TestPassw0rd!2026"


def _client(tmp_path, monkeypatch):
    monkeypatch.delenv("BREEZY_LLM_API_KEY", raising=False)
    users = [UserAccount.create("admin", "tenant-demo", "admin", "password123")]
    app = build_app(master_key=MASTER, api_secret=SECRET, users=users,
                    data_dir=str(tmp_path / "data"))
    return TestClient(app)


def _register(client, username="Alvin Macharia", email="alvin@example.com", password=STRONG):
    return client.post("/api/v1/auth/register",
                       json={"username": username, "email": email, "password": password})


def _auth(client, identifier, password):
    r = client.post("/api/v1/auth/login", json={"username": identifier, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_register_login_by_email_and_private_tenant(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    r = _register(client)
    assert r.status_code == 201, r.text
    token = r.json()["access_token"]
    me = client.get("/api/v1/me", headers={"Authorization": f"Bearer {token}"}).json()
    assert me["username"] == "Alvin Macharia"
    assert me["role"] == "admin"
    assert me["tenant_id"].startswith("tenant-") and me["tenant_id"] != "tenant-demo"

    # Login works with the name (any case) and with the email.
    assert _auth(client, "alvin macharia", STRONG)
    assert _auth(client, "alvin@example.com", STRONG)
    assert client.post("/api/v1/auth/login", json={
        "username": "Alvo4Breezy@gmail.com", "password": "wrong-password1"}).status_code == 401

    # A second account gets its own workspace and cannot see the first one's data.
    r2 = _register(client, "Second User", "second@example.com", "anotherpass123")
    assert r2.status_code == 201
    me2 = client.get("/api/v1/me", headers={"Authorization": f"Bearer {r2.json()['access_token']}"}).json()
    assert me2["tenant_id"] != me["tenant_id"]


def test_register_validation_duplicates_and_persistence(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    assert _register(client, username="A", email="a@example.com").status_code == 400
    assert _register(client, email="not-an-email").status_code == 400
    assert _register(client, password="short1").status_code == 400
    assert _register(client, password="alllettersonly").status_code == 400
    assert _register(client, username="Bad:Name").status_code == 400

    assert _register(client).status_code == 201
    # Same email or username (any case) is refused.
    assert _register(client, username="Someone Else").status_code == 409
    assert _register(client, email="ALVO4BREEZY@gmail.com").status_code == 409

    # The account persists when the server starts again on the same data directory.
    app2 = build_app(master_key=MASTER, api_secret=SECRET, users=[],
                     data_dir=str(tmp_path / "data"))
    client2 = TestClient(app2)
    assert _auth(client2, "alvin@example.com", STRONG)
    # The stored file has no plaintext password.
    text = (Path(tmp_path) / "data" / "users.json").read_text(encoding="utf-8")
    assert STRONG not in text and "pbkdf2_sha256$" in text


def test_create_user_cli(tmp_path, monkeypatch):
    from breezy_bot.cli import build_parser, main

    monkeypatch.delenv("BREEZY_DATABASE_URL", raising=False)
    args = build_parser().parse_args([
        "create-user", "--username", "Alvin Macharia", "--email", "alvin@example.com",
        "--password", STRONG, "--data-dir", str(tmp_path / "data"),
    ])
    assert args.func.__name__ == "cmd_create_user"
    assert main(["create-user", "--username", "Alvin Macharia", "--email", "alvin@example.com",
                 "--password", STRONG, "--data-dir", str(tmp_path / "data")]) == 0
    store = UserStore(tmp_path / "data" / "users.json")
    user = store.find("alvin@example.com")
    assert user is not None and user.username == "Alvin Macharia" and user.role.value == "admin"
    assert main(["create-user", "--username", "Alvin Macharia", "--email", "other@example.com",
                 "--password", STRONG, "--data-dir", str(tmp_path / "data")]) == 1


def test_paper_trading_endpoint_runs_full_order_path(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    h = _auth(client, "admin", "password123")
    r = client.post("/api/v1/paper/run", headers=h, json={
        "strategy": "regime_trend", "source": "synthetic", "bars": 700, "seed": 5,
        "symbol": "BTC/USDT", "interval": "1h", "starting_cash": 10000,
    })
    assert r.status_code == 200, r.text
    body = r.json()
    for key in ("ending_equity", "total_return", "realized_pnl", "fees_paid", "fills",
                "fills_count", "rejected_count", "equity_curve", "reconciliation",
                "audit_chain_ok", "starting_cash", "note"):
        assert key in body
    assert body["fills_count"] == len(body["fills"])
    assert body["reconciliation"] is not None and "ok" in body["reconciliation"]
    assert "not a forecast" in body["note"].lower()
    assert body["audit_chain_ok"] is True
    # Viewer role cannot run paper trading.
    viewer = UserAccount.create("vera", "tenant-demo", "viewer", "password123")
    app2 = build_app(master_key=MASTER, api_secret=SECRET, users=[viewer],
                     data_dir=str(tmp_path / "data2"))
    c2 = TestClient(app2)
    hv = _auth(c2, "vera", "password123")
    assert c2.post("/api/v1/paper/run", headers=hv, json={
        "strategy": "vol_trend", "source": "synthetic", "bars": 400}).status_code == 403
    # Unknown strategy is a clear 400.
    assert client.post("/api/v1/paper/run", headers=h, json={
        "strategy": "nope", "source": "synthetic", "bars": 400}).status_code == 400


def _write_cache(data_dir: Path, symbols: list[str], bars: int = 1100) -> None:
    market = data_dir / "market"
    market.mkdir(parents=True, exist_ok=True)
    base = synthetic_candles(symbol="BTC/USDT", n=bars, seed=11, interval=timedelta(days=1))
    for i, sym in enumerate(symbols):
        candles = [
            Candle(symbol=sym, ts=c.ts, open=c.open, high=c.high, low=c.low,
                   close=c.close, volume=c.volume)
            for c in base
        ]
        candles_to_csv(candles, market / f"okx_{sym.replace('/', '')}_1d.csv")


def test_markets_scan_endpoint_runs_gate_per_market(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    h = _auth(client, "admin", "password123")
    symbols = ["BTC/USDT", "ETH/USDT"]
    _write_cache(Path(tmp_path) / "data", symbols)
    r = client.post("/api/v1/markets/scan", headers=h, json={
        "strategy": "regime_trend", "venue": "okx", "interval": "1d",
        "bars": 1100, "symbols": symbols,
    })
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["summary"]["markets"] == 2 and body["summary"]["completed"] == 2
    for row in body["results"]:
        assert row["ok"] is True
        assert row["symbol"] in symbols
        assert row["gate_total"] == 9
        assert row["verdict"] in ("PROMOTE", "REJECT")
        assert row["gate_score"].endswith("/9")
        assert isinstance(row["failed_checks"], list)
        assert row["windows"] >= 1
    assert "took_seconds" in body
    assert client.post("/api/v1/markets/scan", headers=h, json={
        "strategy": "regime_trend", "symbols": ["<bad>"]}).status_code == 400
    assert client.post("/api/v1/markets/scan", headers=h, json={
        "strategy": "nope"}).status_code == 400


def test_connection_passphrase_is_sealed_and_verify_is_sandboxed(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    h = _auth(client, "admin", "password123")
    secret = "okx-demo-secret-value-123456"
    passphrase = "okx-demo-passphrase-789"
    r = client.post("/api/v1/connections", headers=h, json={
        "venue": "okx", "label": "OKX demo", "api_key": "okx-demo-key-abcdef",
        "api_secret": secret, "passphrase": passphrase, "permissions": ["read", "trade"],
    })
    assert r.status_code == 201, r.text
    body = r.json()
    assert secret not in r.text and passphrase not in r.text
    assert body["has_passphrase"] is True and body["label"] == "OKX demo"
    cid = body["connection_id"]
    listed = client.get("/api/v1/connections", headers=h)
    assert secret not in listed.text and passphrase not in listed.text

    seen = {}

    class FakeReport:
        ok = True
        order_cycle_tested = True
        venue = "okx"
        from types import SimpleNamespace
        checks = [SimpleNamespace(name="order_submit", passed=True, detail="ack=ACK")]

        def to_dict(self):
            return {"venue": "okx", "sandbox": True, "symbol": "BTC/USDT", "public_ok": True,
                    "ok": True, "order_cycle_tested": True,
                    "checks": [{"name": "order_submit", "passed": True, "detail": "ack=ACK"}]}

    def fake_verify(venue="okx", symbol="BTC/USDT", **kwargs):
        seen.update(venue=venue, symbol=symbol, **kwargs)
        return FakeReport()

    monkeypatch.setattr(app_module, "verify_adapter", fake_verify)
    v = client.post(f"/api/v1/connections/{cid}/verify", headers=h, json={"symbol": "BTC/USDT"})
    assert v.status_code == 200, v.text
    assert v.json()["ok"] is True and v.json()["sandbox"] is True
    assert seen["sandbox"] is True
    assert seen["api_key"] == "okx-demo-key-abcdef"
    assert seen["api_secret"] == secret and seen["password"] == passphrase
    assert secret not in v.text and passphrase not in v.text
    # Malicious permissions are still refused.
    bad = client.post("/api/v1/connections", headers=h, json={
        "venue": "okx", "api_key": "key12345", "api_secret": "secret12345",
        "permissions": ["read", "trade", "withdraw"], "passphrase": "x",
    })
    assert bad.status_code == 400


def test_assistant_status_and_test_endpoints(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    h = _auth(client, "admin", "password123")
    s = client.get("/api/v1/assistant/status", headers=h)
    assert s.status_code == 200
    assert s.json()["configured"] is False and s.json()["mode"] == "builtin"
    t = client.post("/api/v1/assistant/test", headers=h)
    assert t.status_code == 200, t.text
    assert t.json()["mode"] == "builtin"
    assert "Sharpe" in t.json()["answer"]


def test_dashboard_page_has_new_pages_and_signup(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    page = client.get("/").text
    assert client.get("/assets/dashboard.css").status_code == 200
    assert client.get("/assets/dashboard2.js").status_code == 200
    js = client.get("/assets/dashboard.js").text + client.get("/assets/dashboard2.js").text
    for marker in ("Create account", "Paper trading", "All 10 markets", "Broker &amp; AI",
                   "Risk &amp; audit", "Test hosted AI", "Order book"):
        assert marker in page, marker
    for marker in ("Verify on demo", "Update password", "Send reset link", "use_order_book"):
        assert marker in js, marker


def test_change_password_requires_current_and_updates_login(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    r = client.post("/api/v1/auth/register", json={
        "username": "Change User", "email": "change@example.com", "password": "OldPassw0rd!1"})
    assert r.status_code == 201, r.text
    h = {"Authorization": f"Bearer {r.json()['access_token']}"}

    bad = client.post("/api/v1/me/password", headers=h, json={
        "current_password": "WrongPassw0rd!1", "new_password": "NewPassw0rd!2"})
    assert bad.status_code == 400 and "Current password" in bad.json()["detail"]

    weak = client.post("/api/v1/me/password", headers=h, json={
        "current_password": "OldPassw0rd!1", "new_password": "short"})
    assert weak.status_code == 400

    ok = client.post("/api/v1/me/password", headers=h, json={
        "current_password": "OldPassw0rd!1", "new_password": "NewPassw0rd!2"})
    assert ok.status_code == 200, ok.text
    assert ok.json()["changed"] is True and ok.json()["access_token"]
    assert client.post("/api/v1/auth/login", json={
        "username": "change@example.com", "password": "OldPassw0rd!1"}).status_code == 401
    assert client.post("/api/v1/auth/login", json={
        "username": "change@example.com", "password": "NewPassw0rd!2"}).status_code == 200
    audit = client.get("/api/v1/audit?limit=20", headers=h).json()
    assert any(e.get("event_type") == "password_changed" for e in audit["entries"])


def test_password_reset_link_token_is_single_use(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    r = client.post("/api/v1/auth/register", json={
        "username": "Reset User", "email": "reset@example.com", "password": "OldPassw0rd!1"})
    assert r.status_code == 201, r.text
    # Without SMTP settings the server says email is not set up.
    client.app.state.email_off = True
    monkeypatch.delenv("BREEZY_SMTP_HOST", raising=False)
    f = client.post("/api/v1/auth/forgot", json={"identifier": "reset@example.com"})
    assert f.status_code == 200 and f.json()["delivery"] == "not_configured"

    sent = []
    monkeypatch.setenv("BREEZY_SMTP_HOST", "smtp.example.com")
    monkeypatch.setattr("breezy_bot.api.app.send_reset_email",
                        lambda to, name, link: sent.append((to, link)) or True)
    f = client.post("/api/v1/auth/forgot", json={"identifier": "reset@example.com"})
    assert f.status_code == 200 and f.json()["sent"] is True
    assert sent and sent[0][0] == "reset@example.com" and "?reset=" in sent[0][1]
    token = sent[0][1].split("?reset=")[1]
    # unknown address gets the same reply and sends no mail
    assert client.post("/api/v1/auth/forgot", json={"identifier": "nobody@example.com"}).json()["message"] == f.json()["message"]
    assert len(sent) == 1

    ok = client.post("/api/v1/auth/reset", json={"token": token, "new_password": "NewPassw0rd!2"})
    assert ok.status_code == 200, ok.text
    again = client.post("/api/v1/auth/reset", json={"token": token, "new_password": "Another1!Pass"})
    assert again.status_code == 400
    assert client.post("/api/v1/auth/login", json={
        "username": "reset@example.com", "password": "NewPassw0rd!2"}).status_code == 200


def test_paper_trading_can_use_live_order_book_prices(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    h = _auth(client, "admin", "password123")
    seen = {}

    def fake_book(symbol, venue="okx", limit=5):
        seen.update(symbol=symbol, venue=venue)
        return {"venue": venue, "symbol": symbol, "timestamp": 1,
                "bids": [[100.0, 1.0]], "asks": [[101.0, 1.0]]}

    monkeypatch.setattr("breezy_bot.api.app.fetch_order_book", fake_book)
    r = client.post("/api/v1/paper/run", headers=h, json={
        "strategy": "buy_and_hold", "source": "synthetic", "symbol": "BTC/USDT",
        "interval": "1d", "bars": 400, "use_order_book": True})
    assert r.status_code == 200, r.text
    body = r.json()
    assert seen == {"symbol": "BTC/USDT", "venue": "okx"}
    assert body["order_book"]["bid"] == 100.0 and body["order_book"]["ask"] == 101.0
    assert "order book" in body["note"]
    # Without the toggle no order book is fetched.
    seen.clear()
    r2 = client.post("/api/v1/paper/run", headers=h, json={
        "strategy": "buy_and_hold", "source": "synthetic", "symbol": "BTC/USDT",
        "interval": "1d", "bars": 400})
    assert r2.status_code == 200 and r2.json()["order_book"] is None and not seen
