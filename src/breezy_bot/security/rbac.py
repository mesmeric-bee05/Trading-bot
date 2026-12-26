"""Roles and permissions for the control plane. Tenant checks are separate and mandatory."""

from __future__ import annotations

from enum import Enum


class Role(str, Enum):
    ADMIN = "admin"
    TRADER = "trader"
    VIEWER = "viewer"
    AUDITOR = "auditor"


PERMISSIONS: dict[Role, set[str]] = {
    Role.ADMIN: {
        "connections:read", "connections:write", "connections:delete",
        "deployments:read", "deployments:write", "risk:read", "risk:write",
        "killswitch:trigger", "killswitch:reset", "audit:read", "backtests:run",
        "users:manage",
    },
    Role.TRADER: {
        "connections:read", "connections:write", "deployments:read", "deployments:write",
        "risk:read", "killswitch:trigger", "audit:read", "backtests:run",
    },
    Role.VIEWER: {
        "connections:read", "deployments:read", "risk:read", "audit:read",
    },
    Role.AUDITOR: {
        "connections:read", "deployments:read", "risk:read", "audit:read",
    },
}


class ForbiddenError(PermissionError):
    pass


def has_permission(role: Role | str, permission: str) -> bool:
    try:
        r = role if isinstance(role, Role) else Role(role)
    except ValueError:
        return False
    return permission in PERMISSIONS.get(r, set())


def require_permission(role: Role | str, permission: str) -> None:
    if not has_permission(role, permission):
        raise ForbiddenError(f"role {role!r} lacks permission {permission!r}")
