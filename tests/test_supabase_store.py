"""Tests for the optional PostgreSQL (Supabase) persistence backend wiring."""

from __future__ import annotations

import os
from decimal import Decimal

import pytest

from breezy_bot.api.auth import UserAccount, UserStore
from breezy_bot.api.service import ControlPlane
from breezy_bot.security.rbac import Role

MASTER = "test-master-key-that-is-long-enough-1234"


class FakeBackend:
    """In-memory stand-in with the same methods as PostgresBackend."""

    def __init__(self) -> None:
        self.users: dict[str, dict] = {}
        self.connections: dict[str, dict] = {}
        self.policies: dict[str, dict] = {}

    def load_users(self) -> list[dict]:
        return [dict(u) for u in self.users.values()]

    def insert_user(self, rec: dict) -> None:
        key = str(rec["username"]).casefold()
        email = str(rec.get("email") or "").casefold()
        if key in self.users or any(
            str(u.get("email") or "").casefold() == email for u in self.users.values() if email
        ):
            raise ValueError("An account with this email or username already exists.")
        self.users[key] = dict(rec)

    def upsert_user(self, rec: dict) -> None:
        self.users[str(rec["username"]).casefold()] = dict(rec)

    def load_connections(self) -> list[dict]:
        return [dict(c) for c in self.connections.values()]

    def save_connection(self, rec: dict) -> None:
        self.connections[rec["connection_id"]] = dict(rec)

    def delete_connection(self, tenant_id: str, connection_id: str) -> bool:
        rec = self.connections.get(connection_id)
        if rec is not None and rec["tenant_id"] == tenant_id:
            del self.connections[connection_id]
            return True
        return False

    def load_policies(self) -> list[dict]:
        return [{"tenant_id": k, "policy": dict(v)} for k, v in self.policies.items()]

    def save_policy(self, tenant_id: str, policy: dict) -> None:
        self.policies[tenant_id] = dict(policy)


def test_users_persist_in_backend_across_restarts(tmp_path):
    backend = FakeBackend()
    store = UserStore(tmp_path / "users.json", backend=backend)
    user = UserAccount.create("Alvin Macharia", "tenant-abcd1234", Role.ADMIN,
                              "TestPassw0rd!2026", email="alvo4breezy@gmail.com")
    store.add(user)

    assert "alvin macharia" in backend.users
    reloaded = UserStore(tmp_path / "users.json", backend=backend)
    found = reloaded.find("ALVO4BREEZY@gmail.com")
    assert found is not None and found.username == "Alvin Macharia"
    assert reloaded.count() == 1


def test_duplicate_account_is_rejected_by_backend(tmp_path):
    backend = FakeBackend()
    store = UserStore(tmp_path / "users.json", backend=backend)
    store.add(UserAccount.create("alvin", "tenant-11111111", Role.ADMIN, "Passw0rd12345",
                                 email="a@example.com"))
    with pytest.raises(ValueError, match="already exists"):
        store.add(UserAccount.create("other", "tenant-22222222", Role.ADMIN, "Passw0rd12345",
                                     email="A@example.com"))
    assert store.count() == 1


def test_seed_upserts_bootstrap_user_into_backend(tmp_path):
    backend = FakeBackend()
    store = UserStore(tmp_path / "users.json", backend=backend)
    admin = UserAccount.create("admin", "tenant-demo", Role.ADMIN, "change-me-now-123")
    store.seed([admin])
    assert backend.users["admin"]["tenant_id"] == "tenant-demo"


def test_connections_are_saved_encrypted_and_restored(tmp_path):
    backend = FakeBackend()
    plane = ControlPlane(master_key=MASTER, data_dir=tmp_path, backend=backend)
    conn = plane.add_connection(
        "tenant-11111111", "okx", "my-api-key-value", "my-secret-value", ["read", "trade"],
        actor="alvin", passphrase="my-passphrase", label="OKX demo", sandbox=True,
    )
    saved = backend.connections[conn.connection_id]
    assert "my-secret-value" not in str(saved)
    assert "my-passphrase" not in str(saved)
    assert saved["has_passphrase"] is True

    restarted = ControlPlane(master_key=MASTER, data_dir=tmp_path, backend=backend)
    restored = restarted.get_connection("tenant-11111111", conn.connection_id)
    assert restored is not None
    assert restored.public()["label"] == "OKX demo"
    assert restarted.decrypt_secret("tenant-11111111", conn.connection_id, "api_secret") == "my-secret-value"
    assert restarted.decrypt_secret("tenant-11111111", conn.connection_id, "passphrase") == "my-passphrase"

    # Another tenant cannot read it.
    assert restarted.get_connection("tenant-99999999", conn.connection_id) is None

    assert restarted.delete_connection("tenant-11111111", conn.connection_id, actor="alvin")
    assert conn.connection_id not in backend.connections


def test_risk_policy_is_saved_and_restored(tmp_path):
    backend = FakeBackend()
    plane = ControlPlane(master_key=MASTER, data_dir=tmp_path, backend=backend)
    policy = plane.risk_policy("tenant-11111111")
    policy.max_drawdown_pct = Decimal("8.0")
    plane.set_risk_policy("tenant-11111111", policy)
    assert Decimal(str(backend.policies["tenant-11111111"]["max_drawdown_pct"])) == Decimal("8.0")

    restarted = ControlPlane(master_key=MASTER, data_dir=tmp_path, backend=backend)
    assert restarted.risk_policy("tenant-11111111").max_drawdown_pct == Decimal("8.0")
    # A different tenant still gets the default policy, not the saved one.
    assert restarted.risk_policy("tenant-22222222").max_drawdown_pct == Decimal("10.0")


def test_corrupt_policy_row_is_skipped(tmp_path):
    backend = FakeBackend()
    backend.policies["tenant-11111111"] = {"max_drawdown_pct": "not-a-number"}
    plane = ControlPlane(master_key=MASTER, data_dir=tmp_path, backend=backend)
    assert plane.risk_policy("tenant-11111111").max_drawdown_pct == Decimal("10.0")


TEST_DB = os.environ.get("BREEZY_TEST_DATABASE_URL", "").strip()


@pytest.mark.skipif(not TEST_DB, reason="BREEZY_TEST_DATABASE_URL is not set")
def test_postgres_backend_roundtrip():
    """Runs only when a disposable PostgreSQL database URL is provided."""
    from breezy_bot.api.pgstore import PostgresBackend

    backend = PostgresBackend(TEST_DB)
    backend.init_schema()
    assert backend.ping()
    tenant = "tenant-testpg01"
    email = "pgtest@example.com"
    try:
        backend.insert_user({
            "username": "PG Test User", "email": email, "tenant_id": tenant,
            "role": "admin", "password_hash": "pbkdf2_sha256$1$00$00",
        })
        found = [u for u in backend.load_users() if u["email"] == email]
        assert len(found) == 1 and found[0]["tenant_id"] == tenant
        with pytest.raises(ValueError, match="already exists"):
            backend.insert_user({
                "username": "PG Other", "email": email, "tenant_id": tenant,
                "role": "admin", "password_hash": "x",
            })
        backend.save_connection({
            "connection_id": "conn-testpg01", "tenant_id": tenant, "venue": "okx",
            "api_key_masked": "my***ue", "api_secret_masked": "my***ue",
            "permissions": ["read"], "sealed": {"api_key": "x"}, "label": "pg",
            "sandbox": True, "has_passphrase": False,
        })
        conns = [c for c in backend.load_connections() if c["connection_id"] == "conn-testpg01"]
        assert len(conns) == 1 and conns[0]["permissions"] == ["read"]
        backend.save_policy(tenant, {"max_drawdown_pct": "8.0"})
        pol = [p for p in backend.load_policies() if p["tenant_id"] == tenant]
        assert pol and pol[0]["policy"]["max_drawdown_pct"] == "8.0"
    finally:
        import psycopg

        with psycopg.connect(TEST_DB, autocommit=True) as db:
            db.execute("delete from public.breezy_users where email_key = %s", (email,))
            db.execute("delete from public.breezy_connections where connection_id = %s",
                       ("conn-testpg01",))
            db.execute("delete from public.breezy_risk_policies where tenant_id = %s", (tenant,))
        backend.close()
