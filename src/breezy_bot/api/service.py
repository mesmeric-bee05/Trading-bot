"""Control-plane service: tenants, encrypted connections, policies, kill switches, audit."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from ..config import RiskPolicy, load_risk_policy
from ..connectors.validator import validate_key_permissions
from ..core import new_id
from ..observability import Metrics
from ..risk.killswitch import KillSwitch
from ..security.audit import AuditLog
from ..security.crypto import SecretBox, mask_secret


@dataclass
class StoredConnection:
    connection_id: str
    tenant_id: str
    venue: str
    api_key_masked: str
    api_secret_masked: str
    permissions: list[str]
    sealed: dict[str, str]
    label: str = ""
    sandbox: bool = True
    has_passphrase: bool = False

    def public(self) -> dict[str, Any]:
        return {
            "connection_id": self.connection_id, "venue": self.venue,
            "api_key": self.api_key_masked, "api_secret": self.api_secret_masked,
            "permissions": self.permissions, "label": self.label,
            "sandbox": self.sandbox, "has_passphrase": self.has_passphrase,
        }


class ControlPlane:
    """In-process control plane. It never contains exchange signing logic."""

    def __init__(self, master_key: str, data_dir: str | Path = "data") -> None:
        self.box = SecretBox(master_key)
        self.data_dir = Path(data_dir)
        self.audit_dir = self.data_dir / "audit"
        self._default_policy = load_risk_policy()
        self.metrics = Metrics()
        self._lock = threading.RLock()
        self._connections: dict[str, dict[str, StoredConnection]] = {}
        self._policies: dict[str, RiskPolicy] = {}
        self._killswitches: dict[str, KillSwitch] = {}
        self._audits: dict[str, AuditLog] = {}

    # -- per-tenant objects -------------------------------------------------
    def kill_switch(self, tenant_id: str) -> KillSwitch:
        with self._lock:
            if tenant_id not in self._killswitches:
                self._killswitches[tenant_id] = KillSwitch(
                    self.audit_dir / f"killswitch_{tenant_id}.json"
                )
            return self._killswitches[tenant_id]

    def audit(self, tenant_id: str) -> AuditLog:
        with self._lock:
            if tenant_id not in self._audits:
                self._audits[tenant_id] = AuditLog(self.audit_dir / f"audit_{tenant_id}.jsonl")
            return self._audits[tenant_id]

    def risk_policy(self, tenant_id: str) -> RiskPolicy:
        with self._lock:
            return self._policies.get(tenant_id) or self._default_policy.model_copy(deep=True)

    def set_risk_policy(self, tenant_id: str, policy: RiskPolicy) -> RiskPolicy:
        with self._lock:
            self._policies[tenant_id] = policy
            return policy

    # -- connections --------------------------------------------------------
    def add_connection(self, tenant_id: str, venue: str, api_key: str, api_secret: str,
                       permissions: list[str], actor: str, *, passphrase: Optional[str] = None,
                       label: str = "", sandbox: bool = True) -> StoredConnection:
        check = validate_key_permissions(permissions)
        if not check.ok:
            self.audit(tenant_id).record(
                "connection_rejected", {"venue": venue, "reason": check.message},
                tenant_id=tenant_id, actor=actor,
            )
            raise ValueError(check.message)
        if not api_key or not api_secret:
            raise ValueError("api_key and api_secret are required")
        sealed = {
            "api_key": self.box.encrypt(api_key, tenant_id),
            "api_secret": self.box.encrypt(api_secret, tenant_id),
        }
        passphrase = (passphrase or "").strip() or None
        if passphrase:
            sealed["passphrase"] = self.box.encrypt(passphrase, tenant_id)
        label = " ".join(str(label or "").split())[:60]
        conn = StoredConnection(
            connection_id=new_id("conn"), tenant_id=tenant_id, venue=venue,
            api_key_masked=mask_secret(api_key), api_secret_masked=mask_secret(api_secret),
            permissions=list(permissions), sealed=sealed, label=label,
            sandbox=bool(sandbox), has_passphrase=bool(passphrase),
        )
        with self._lock:
            self._connections.setdefault(tenant_id, {})[conn.connection_id] = conn
        self.audit(tenant_id).record(
            "connection_created",
            {"connection_id": conn.connection_id, "venue": venue,
             "permissions": list(permissions), "sandbox": bool(sandbox),
             "has_passphrase": bool(passphrase)},
            tenant_id=tenant_id, actor=actor,
        )
        return conn

    def list_connections(self, tenant_id: str) -> list[StoredConnection]:
        with self._lock:
            return list(self._connections.get(tenant_id, {}).values())

    def get_connection(self, tenant_id: str, connection_id: str) -> Optional[StoredConnection]:
        with self._lock:
            return self._connections.get(tenant_id, {}).get(connection_id)

    def delete_connection(self, tenant_id: str, connection_id: str, actor: str) -> bool:
        with self._lock:
            conn = self._connections.get(tenant_id, {}).pop(connection_id, None)
        if conn is not None:
            self.audit(tenant_id).record(
                "connection_deleted", {"connection_id": connection_id},
                tenant_id=tenant_id, actor=actor,
            )
            return True
        return False

    def decrypt_secret(self, tenant_id: str, connection_id: str, field: str = "api_secret") -> str:
        """Only a narrowly scoped worker should call this. Result is never returned by the API."""
        conn = self.get_connection(tenant_id, connection_id)
        if conn is None:
            raise KeyError("connection not found for tenant")
        return self.box.decrypt(conn.sealed[field], tenant_id)
