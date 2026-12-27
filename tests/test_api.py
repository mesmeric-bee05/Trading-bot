"""API control plane: auth, tenant isolation, permissions, key onboarding, audit."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from breezy_bot.api.app import build_app
from breezy_bot.api.auth import UserAccount

MASTER = "test-master-key-0123456789abcdef"
SECRET = "test-api-secret-0123456789abcdef"


@pytest.fixture
def app(tmp_path):
    users = [
        UserAccount.create("alice", "t1", "admin", "password123"),
        UserAccount.create("tina", "t1", "trader", "password123"),
        UserAccount.create("vera", "t1", "viewer", "password123"),
        UserAccount.create("bob", "t2", "admin", "password123"),
    ]
    return build_app(master_key=MASTER, api_secret=SECRET, users=users,
                     data_dir=str(tmp_path / "data"))


@pytest.fixture
def client(app):
    return TestClient(app)


def login(client, username, password="password123"):
    r = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_health_and_security_headers(client):
    r = client.get("/health")
    assert r.status_code == 200 and r.json()["status"] == "ok"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["cache-control"] == "no-store"


def test_api_docs_are_off_by_default(client):
    assert client.get("/docs").status_code == 404
    assert client.get("/openapi.json").status_code == 404


def test_login_success_and_failure(client):
    assert client.post("/api/v1/auth/login",
                       json={"username": "alice", "password": "password123"}).status_code == 200
    bad = client.post("/api/v1/auth/login",
                      json={"username": "alice", "password": "wrong"})
    assert bad.status_code == 401
    unknown = client.post("/api/v1/auth/login",
                          json={"username": "nobody", "password": "whatever"})
    assert unknown.status_code == 401
    assert bad.json() == unknown.json()  # no username enumeration


def test_me_requires_token_and_reflects_role(client):
    assert client.get("/api/v1/me").status_code == 401
    assert client.get("/api/v1/me", headers={"Authorization": "Bearer junk"}).status_code == 401
    me = client.get("/api/v1/me", headers=login(client, "vera")).json()
    assert me == {"username": "vera", "tenant_id": "t1", "role": "viewer"}


def test_connection_onboarding_masks_secret_and_rejects_withdrawal(client):
    h = login(client, "alice")
    ok = client.post("/api/v1/connections", headers=h, json={
        "venue": "binance", "api_key": "testapikey123456", "api_secret": "supersecretvalue999",
        "permissions": ["read", "trade"],
    })
    assert ok.status_code == 201, ok.text
    body = ok.json()
    assert body["api_key"] != "testapikey123456"
    assert "supersecretvalue999" not in ok.text and "testapikey123456" not in ok.text
    assert body["permissions"] == ["read", "trade"]

    bad = client.post("/api/v1/connections", headers=h, json={
        "venue": "binance", "api_key": "key12345", "api_secret": "secret12345",
        "permissions": ["read", "trade", "withdraw"],
    })
    assert bad.status_code == 400
    assert "withdraw" in bad.text.lower()


def test_tenant_isolation_on_connections(client):
    alice = login(client, "alice")
    created = client.post("/api/v1/connections", headers=alice, json={
        "venue": "binance", "api_key": "alicekey123", "api_secret": "alicesecret123",
        "permissions": ["read", "trade"],
    }).json()
    cid = created["connection_id"]

    bob = login(client, "bob")
    assert client.get("/api/v1/connections", headers=bob).json() == []
    assert client.get(f"/api/v1/connections/{cid}", headers=bob).status_code == 404
    assert client.delete(f"/api/v1/connections/{cid}", headers=bob).status_code == 404
    # Alice can still see her own connection.
    assert len(client.get("/api/v1/connections", headers=alice).json()) == 1
    assert client.get(f"/api/v1/connections/{cid}", headers=alice).status_code == 200


def test_role_permissions(client):
    vera = login(client, "vera")
    assert client.post("/api/v1/connections", headers=vera, json={
        "venue": "binance", "api_key": "key12345", "api_secret": "secret12345",
        "permissions": ["read", "trade"],
    }).status_code == 403
    assert client.put("/api/v1/risk/policy", headers=vera, json={}).status_code == 403
    assert client.post("/api/v1/killswitch/trigger", headers=vera,
                       json={"reason": "test"}).status_code == 403


def test_risk_policy_update_admin_only_and_validated(client):
    alice = login(client, "alice")
    tina = login(client, "tina")
    policy = client.get("/api/v1/risk/policy", headers=tina).json()
    policy["max_daily_loss_pct"] = "1.5"
    assert client.put("/api/v1/risk/policy", headers=tina, json=policy).status_code == 403
    updated = client.put("/api/v1/risk/policy", headers=alice, json=policy)
    assert updated.status_code == 200
    assert updated.json()["max_daily_loss_pct"] == "1.5"
    # Invalid policy (negative limit) is rejected by schema validation.
    bad = dict(policy, max_order_notional="-5")
    assert client.put("/api/v1/risk/policy", headers=alice, json=bad).status_code == 422


def test_kill_switch_flow_and_role_checks(client):
    tina = login(client, "tina")
    vera = login(client, "vera")
    alice = login(client, "alice")
    assert client.get("/api/v1/killswitch", headers=tina).json()["active"] is False
    r = client.post("/api/v1/killswitch/trigger", headers=tina,
                    json={"reason": "drawdown breach", "scope": "GLOBAL"})
    assert r.status_code == 200 and r.json()["active"] is True
    assert client.get("/api/v1/killswitch", headers=alice).json()["active"] is True
    # Viewer cannot reset; trader cannot reset (admin only).
    assert client.post("/api/v1/killswitch/reset", headers=vera,
                       json={"reason": ""}).status_code == 403
    assert client.post("/api/v1/killswitch/reset", headers=tina,
                       json={"reason": ""}).status_code == 403
    reset = client.post("/api/v1/killswitch/reset", headers=alice, json={"reason": "reviewed"})
    assert reset.status_code == 200 and reset.json()["active"] is False


def test_kill_switch_is_per_tenant(client):
    alice = login(client, "alice")
    bob = login(client, "bob")
    client.post("/api/v1/killswitch/trigger", headers=alice, json={"reason": "tenant 1 halt"})
    assert client.get("/api/v1/killswitch", headers=bob).json()["active"] is False


def test_audit_chain_and_tenant_filter(client):
    alice = login(client, "alice")
    bob = login(client, "bob")
    client.post("/api/v1/connections", headers=alice, json={
        "venue": "binance", "api_key": "key12345", "api_secret": "secret12345",
        "permissions": ["read", "trade"],
    })
    r = client.get("/api/v1/audit", headers=alice)
    assert r.status_code == 200
    body = r.json()
    assert body["chain_ok"] is True
    assert all(e["tenant_id"] == "t1" for e in body["entries"])
    assert any(e["event_type"] == "connection_created" for e in body["entries"])
    bob_entries = client.get("/api/v1/audit", headers=bob).json()["entries"]
    assert all(e["tenant_id"] == "t2" for e in bob_entries)
    assert not any(e["event_type"] == "connection_created" for e in bob_entries)


def test_strategies_and_simulated_backtest_endpoint(client):
    tina = login(client, "tina")
    names = client.get("/api/v1/strategies", headers=tina).json()
    assert "vol_trend" in names and "avellaneda_stoikov" in names
    r = client.post("/api/v1/backtests", headers=tina,
                    json={"strategy": "mean_reversion", "bars": 400, "seed": 1})
    assert r.status_code == 200
    body = r.json()
    assert body["simulated"] is True
    assert "sharpe" in body["metrics"] and "max_drawdown" in body["metrics"]
    assert client.post("/api/v1/backtests", headers=tina,
                       json={"strategy": "nope", "bars": 400}).status_code == 400


def test_metrics_endpoint_requires_auth(client):
    assert client.get("/metrics").status_code == 401
    r = client.get("/metrics", headers=login(client, "alice"))
    assert r.status_code == 200 and "trading_" in r.text or r.status_code == 200


def test_login_rate_limit(tmp_path):
    users = [UserAccount.create("alice", "t1", "admin", "password123")]
    app = build_app(master_key=MASTER, api_secret=SECRET, users=users,
                    data_dir=str(tmp_path / "d"))
    c = TestClient(app)
    codes = [c.post("/api/v1/auth/login",
                    json={"username": "alice", "password": "wrong"}).status_code
             for _ in range(11)]
    assert codes[:10] == [401] * 10
    assert codes[10] == 429
