"""Authentication for the control plane: PBKDF2 password hashes, HMAC session tokens."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from dataclasses import dataclass
from typing import Optional

from ..security.rbac import Role

PBKDF2_ITERATIONS = 210_000


def hash_password(password: str, salt: Optional[bytes] = None) -> str:
    if len(password) < 8:
        raise ValueError("password must be at least 8 characters")
    salt = salt or os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, iters_s, salt_hex, hash_hex = stored.split("$")
        if scheme != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), int(iters_s)
        )
        return hmac.compare_digest(dk.hex(), hash_hex)
    except Exception:  # noqa: BLE001 - malformed hash fails closed
        return False


@dataclass(frozen=True)
class UserAccount:
    username: str
    tenant_id: str
    role: Role
    password_hash: str

    @classmethod
    def create(cls, username: str, tenant_id: str, role: Role | str, password: str) -> "UserAccount":
        return cls(username=username, tenant_id=tenant_id, role=Role(role),
                   password_hash=hash_password(password))


@dataclass(frozen=True)
class Session:
    username: str
    tenant_id: str
    role: Role
    expires_at: float


class AuthService:
    """Issues and verifies short-lived HMAC-SHA256 session tokens."""

    def __init__(self, secret: str, ttl_seconds: int = 900) -> None:
        if not secret or len(secret) < 16:
            raise ValueError("BREEZY_API_SECRET must be at least 16 characters")
        self._secret = secret.encode("utf-8")
        self.ttl = ttl_seconds

    def issue(self, user: UserAccount, now: Optional[float] = None) -> str:
        now = now if now is not None else time.time()
        payload = {
            "sub": user.username, "tenant": user.tenant_id, "role": user.role.value,
            "exp": now + self.ttl, "jti": secrets.token_hex(8),
        }
        body = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode()).decode()
        sig = hmac.new(self._secret, body.encode("ascii"), hashlib.sha256).hexdigest()
        return f"{body}.{sig}"

    def verify(self, token: str, now: Optional[float] = None) -> Optional[Session]:
        try:
            body, sig = token.split(".", 1)
            expected = hmac.new(self._secret, body.encode("ascii"), hashlib.sha256).hexdigest()
            if not hmac.compare_digest(sig, expected):
                return None
            payload = json.loads(base64.urlsafe_b64decode(body.encode("ascii")))
            now = now if now is not None else time.time()
            if float(payload["exp"]) < now:
                return None
            return Session(username=payload["sub"], tenant_id=payload["tenant"],
                           role=Role(payload["role"]), expires_at=float(payload["exp"]))
        except Exception:  # noqa: BLE001 - malformed token fails closed
            return None
