"""Security: envelope encryption, key permission validation, audit chain, redaction, RBAC."""

import io
import json
import logging

import pytest

from breezy_bot.api.auth import UserAccount, hash_password, verify_password
from breezy_bot.connectors.validator import validate_key_permissions
from breezy_bot.risk.killswitch import KillSwitch
from breezy_bot.security import (
    AuditLog, ForbiddenError, Role, SecretBox, SecretBoxError, SecretRedactingFilter,
    has_permission, inclusion_proof, merkle_root, require_permission, verify_inclusion,
)

MASTER = "test-master-key-0123456789abcdef"


# -- encryption ------------------------------------------------------------
def test_secretbox_roundtrip_and_random_nonce():
    box = SecretBox(MASTER)
    c1 = box.encrypt("api-secret-value", "tenant-a")
    c2 = box.encrypt("api-secret-value", "tenant-a")
    assert c1 != c2
    assert "api-secret-value" not in c1
    assert box.decrypt(c1, "tenant-a") == "api-secret-value"
    assert box.decrypt(c2, "tenant-a") == "api-secret-value"


def test_secretbox_tenant_isolation():
    box = SecretBox(MASTER)
    token = box.encrypt("api-secret-value", "tenant-a")
    with pytest.raises(SecretBoxError):
        box.decrypt(token, "tenant-b")


def test_secretbox_wrong_master_key_fails():
    token = SecretBox(MASTER).encrypt("secret", "t")
    with pytest.raises(SecretBoxError):
        SecretBox("another-master-key-0123456789abcdef").decrypt(token, "t")


def test_secretbox_requires_strong_key():
    with pytest.raises(ValueError):
        SecretBox("short")
    with pytest.raises(ValueError):
        SecretBox("")


# -- API key permission validation -----------------------------------------
def test_accepts_trade_and_read_only():
    r = validate_key_permissions(["read", "trade"])
    assert r.ok and set(r.allowed) == {"read", "trade"}


@pytest.mark.parametrize("perms", [
    ["read", "withdraw"], ["trade", "transfer"], ["admin", "trade"], ["manage"],
    ["read", "internal_transfer"], ["read", "send"], [], ["unknown_scope"],
    ["spot_trade", "funding"],
])
def test_rejects_dangerous_unknown_or_empty(perms):
    r = validate_key_permissions(perms)
    assert not r.ok
    assert r.message


# -- audit log -------------------------------------------------------------
def test_audit_chain_verifies_and_detects_tamper(tmp_path):
    log = AuditLog(tmp_path / "audit.jsonl")
    for i in range(5):
        log.record("order_submitted", {"i": i}, tenant_id="t1", actor="alice")
    ok, bad = log.verify()
    assert ok and bad == [] and log.length == 5

    # Merkle root and inclusion proofs.
    hashes = [r["hash"] for r in log.entries(limit=10)]
    root = merkle_root(hashes)
    assert root == log.merkle() and len(root) == 64
    for idx, h in enumerate(hashes):
        assert verify_inclusion(h, inclusion_proof(hashes, idx), root)
    assert not verify_inclusion("0" * 64, inclusion_proof(hashes, 0), root)

    # Tamper with a payload directly in the file.
    lines = (tmp_path / "audit.jsonl").read_text().splitlines()
    rec = json.loads(lines[2])
    rec["payload"]["i"] = 999
    lines[2] = json.dumps(rec)
    (tmp_path / "audit.jsonl").write_text("\n".join(lines) + "\n")
    ok2, bad2 = log.verify()
    assert not ok2 and 3 in bad2


def test_audit_tenant_filter(tmp_path):
    log = AuditLog(tmp_path / "a.jsonl")
    log.record("x", {}, tenant_id="t1")
    log.record("y", {}, tenant_id="t2")
    assert [e["event_type"] for e in log.entries(tenant_id="t1")] == ["x"]
    assert [e["event_type"] for e in log.entries(tenant_id="t2")] == ["y"]


# -- redaction -------------------------------------------------------------
def test_logging_filter_redacts_secret():
    filt = SecretRedactingFilter(["super-secret-key-123"])
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.addFilter(filt)
    logger = logging.getLogger("redaction-test")
    logger.handlers = [handler]
    logger.setLevel(logging.INFO)
    logger.propagate = False
    logger.info("submitting with key super-secret-key-123 to venue")
    out = stream.getvalue()
    assert "super-secret-key-123" not in out
    assert "REDACTED" in out


# -- RBAC ------------------------------------------------------------------
def test_rbac_permissions():
    assert has_permission(Role.ADMIN, "killswitch:reset")
    assert has_permission(Role.TRADER, "killswitch:trigger")
    assert not has_permission(Role.TRADER, "killswitch:reset")
    assert not has_permission(Role.VIEWER, "connections:write")
    assert has_permission(Role.AUDITOR, "audit:read")
    assert not has_permission("nonsense", "audit:read")
    with pytest.raises(ForbiddenError):
        require_permission(Role.VIEWER, "risk:write")


# -- passwords -------------------------------------------------------------
def test_password_hashing():
    h = hash_password("correct horse battery")
    assert h != "correct horse battery"
    assert verify_password("correct horse battery", h)
    assert not verify_password("wrong password", h)
    assert not verify_password("x", "malformed-hash")
    with pytest.raises(ValueError):
        hash_password("short")


def test_user_account_create():
    u = UserAccount.create("alice", "t1", "admin", "password123")
    assert u.role == Role.ADMIN and verify_password("password123", u.password_hash)


def test_kill_switch_requires_operator_and_reason(tmp_path):
    ks = KillSwitch(tmp_path / "ks.json")
    with pytest.raises(ValueError):
        ks.trigger("", "reason")
    with pytest.raises(ValueError):
        ks.trigger("admin", "")
    with pytest.raises(ValueError):
        ks.trigger("admin", "reason", scope="INVALID")
    with pytest.raises(ValueError):
        ks.reset("")
