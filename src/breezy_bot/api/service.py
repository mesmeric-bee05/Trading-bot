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

    def to_record(self) -> dict[str, Any]:
        return {
            "connection_id": self.connection_id, "tenant_id": self.tenant_id,
            "venue": self.venue, "api_key_masked": self.api_key_masked,
            "api_secret_masked": self.api_secret_masked,
            "permissions": list(self.permissions), "sealed": dict(self.sealed),
            "label": self.label, "sandbox": self.sandbox,
            "has_passphrase": self.has_passphrase,
        }

    @classmethod
    def from_record(cls, raw: dict[str, Any]) -> "StoredConnection":
        return cls(
            connection_id=str(raw["connection_id"]), tenant_id=str(raw["tenant_id"]),
            venue=str(raw["venue"]), api_key_masked=str(raw["api_key_masked"]),
            api_secret_masked=str(raw["api_secret_masked"]),
            permissions=list(raw.get("permissions") or []),
            sealed=dict(raw.get("sealed") or {}),
            label=str(raw.get("label") or ""), sandbox=bool(raw.get("sandbox", True)),
            has_passphrase=bool(raw.get("has_passphrase", False)),
        )


class ControlPlane:
    """In-process control plane. It never contains exchange signing logic."""

    def __init__(self, master_key: str, data_dir: str | Path = "data",
                 backend: Optional[Any] = None) -> None:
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
        self.backend = backend
        if backend is not None:
            self._load_from_backend()

    def _load_from_backend(self) -> None:
        """Load saved connections and risk policies; fail closed on errors."""
        try:
            policies = self.backend.load_policies()
            connections = self.backend.load_connections()
        except Exception as exc:  # noqa: BLE001 - do not start with an unknown state
            raise ValueError(
                f"control-plane database is unreachable: {type(exc).__name__}: {exc}"
            ) from exc
        for rec in policies:
            try:
                policy = RiskPolicy.model_validate(rec["policy"])
            except Exception:  # noqa: BLE001 - skip a corrupt row rather than loosen risk
                continue
            self._policies[str(rec["tenant_id"])] = policy
        for rec in connections:
            try:
                conn = StoredConnection.from_record(rec)
            except Exception:  # noqa: BLE001 - skip a corrupt row
                continue
            self._connections.setdefault(conn.tenant_id, {})[conn.connection_id] = conn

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
            if self.backend is not None:
                self.backend.save_policy(tenant_id, policy.model_dump(mode="json"))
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
            if self.backend is not None:
                self.backend.save_connection(conn.to_record())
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
            if self._connections.get(tenant_id, {}).get(connection_id) is None:
                return False
            if self.backend is not None:
                self.backend.delete_connection(tenant_id, connection_id)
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
