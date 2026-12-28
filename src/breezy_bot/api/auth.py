"""Authentication for the control plane: PBKDF2 password hashes, HMAC session tokens.

Users live in a small JSON file under the data directory (mode 0600). Only the
salted PBKDF2 hash is stored, never the password. Accounts created at start-up
from ``BREEZY_USERS`` are seeded into the same store.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from ..security.rbac import Role

PBKDF2_ITERATIONS = 210_000

_USERNAME_RE = re.compile(r"^[\w][\w .'\-]{1,63}$", re.UNICODE)
_EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[A-Za-z]{2,}$")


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


def validate_new_account(username: str, email: str, password: str) -> tuple[str, str, str]:
    """Check and normalise sign-up input. Raises ValueError with a plain message."""
    name = " ".join(str(username or "").split())
    if not _USERNAME_RE.match(name):
        raise ValueError(
            "Username must be 2 to 64 characters: letters, numbers, spaces, dots, "
            "dashes, underscores or apostrophes."
        )
    addr = str(email or "").strip().lower()
    if not _EMAIL_RE.match(addr):
        raise ValueError("Enter a valid email address.")
    pw = str(password or "")
    if len(pw) < 10:
        raise ValueError("Password must be at least 10 characters.")
    if len(pw) > 256:
        raise ValueError("Password must be at most 256 characters.")
    if not any(ch.isalpha() for ch in pw) or not any(ch.isdigit() for ch in pw):
        raise ValueError("Password must include at least one letter and one number.")
    if pw.lower() in {name.lower(), addr}:
        raise ValueError("Password must not be your username or email.")
    return name, addr, pw


def new_tenant_id() -> str:
    """Each self-service account owns a private workspace (tenant)."""
    return "tenant-" + secrets.token_hex(4)


@dataclass(frozen=True)
class UserAccount:
    username: str
    tenant_id: str
    role: Role
    password_hash: str
    email: str = ""

    @classmethod
    def create(cls, username: str, tenant_id: str, role: Role | str, password: str,
               *, email: str = "") -> "UserAccount":
        return cls(username=username, tenant_id=tenant_id, role=Role(role),
                   password_hash=hash_password(password), email=email.strip().lower())

    def to_record(self) -> dict[str, str]:
        return {
            "username": self.username, "email": self.email,
            "tenant_id": self.tenant_id, "role": self.role.value,
            "password_hash": self.password_hash,
        }

    @classmethod
    def from_record(cls, raw: dict[str, str]) -> "UserAccount":
        return cls(
            username=str(raw["username"]), tenant_id=str(raw["tenant_id"]),
            role=Role(str(raw["role"])), password_hash=str(raw["password_hash"]),
            email=str(raw.get("email") or ""),
        )


class UserStore:
    """Thread-safe account store.

    Persisted to ``<data_dir>/users.json`` by default. When a database backend
    (see ``api/pgstore.py``) is given, the database is the source of truth and
    the file is only a local cache.
    """

    def __init__(self, path: str | Path, backend: Optional[object] = None) -> None:
        self.path = Path(path)
        self.backend = backend
        self._lock = threading.RLock()
        self._users: dict[str, UserAccount] = {}
        self._resets_path = self.path.with_name("reset_tokens.json")
        self._resets: dict[str, dict[str, object]] = {}
        self._load_resets()
        self._load()

    # -- password reset tokens (hashed, single use, short lived) -----------
    def _load_resets(self) -> None:
        try:
            if self._resets_path.exists():
                raw = json.loads(self._resets_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    self._resets = {str(k): v for k, v in raw.items() if isinstance(v, dict)}
        except Exception:  # noqa: BLE001 - unreadable reset file starts empty
            self._resets = {}

    def _save_resets(self) -> None:
        self._resets_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._resets_path.with_name(f".reset_tokens.{secrets.token_hex(4)}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(self._resets, fh, indent=2)
        os.replace(tmp, self._resets_path)

    @staticmethod
    def _token_hash(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    def create_reset_token(self, identifier: str, ttl_seconds: int = 1800) -> Optional[str]:
        """Make a one-time reset token for an account that has an email address."""
        user = self.find(identifier)
        if user is None or not user.email:
            return None
        token = secrets.token_urlsafe(32)
        now = time.time()
        with self._lock:
            self._resets = {
                k: v for k, v in self._resets.items()
                if float(v.get("expires_at", 0)) > now
                and str(v.get("username", "")).casefold() != user.username.casefold()
            }
            self._resets[self._token_hash(token)] = {
                "username": user.username, "email": user.email,
                "expires_at": now + ttl_seconds,
            }
            self._save_resets()
        return token

    def reset_password_with_token(self, token: str, new_password: str) -> str:
        """Use a reset token once to set a new password. Raises ValueError if invalid."""
        key = self._token_hash(str(token or "").strip())
        now = time.time()
        with self._lock:
            rec = self._resets.get(key)
            if not rec:
                raise ValueError("This reset link is invalid or has already been used.")
            if float(rec.get("expires_at", 0)) <= now:
                self._resets.pop(key, None)
                self._save_resets()
                raise ValueError("This reset link has expired. Request a new one.")
            username = str(rec["username"])
        self.set_password(username, new_password)
        with self._lock:
            self._resets.pop(key, None)
            self._save_resets()
        return username

    def _load(self) -> None:
        if self.backend is not None:
            try:
                records = self.backend.load_users()  # type: ignore[attr-defined]
            except Exception as exc:  # noqa: BLE001 - fail closed with a clear message
                raise ValueError(
                    f"account database is unreachable: {type(exc).__name__}: {exc}"
                ) from exc
            for rec in records:
                user = UserAccount.from_record(rec)
                self._users[user.username.casefold()] = user
            return
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            records = raw.get("users", []) if isinstance(raw, dict) else []
            for rec in records:
                user = UserAccount.from_record(rec)
                self._users[user.username.casefold()] = user
        except Exception as exc:  # noqa: BLE001 - fail closed with a clear message
            raise ValueError(f"user file {self.path} is unreadable: {exc}") from exc

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f".{self.path.name}.{secrets.token_hex(4)}.tmp")
        payload = {"users": [u.to_record() for u in self._users.values()]}
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, indent=2)
        except Exception:
            tmp.unlink(missing_ok=True)
            raise
        os.replace(tmp, self.path)
        try:
            os.chmod(self.path, 0o600)
        except OSError:  # pragma: no cover - platform dependent
            pass

    def seed(self, users: list[UserAccount]) -> None:
        """Load accounts from the environment. An env account wins on conflict."""
        with self._lock:
            changed = False
            for user in users:
                key = user.username.casefold()
                if self._users.get(key) != user:
                    if self.backend is not None:
                        self.backend.upsert_user(user.to_record())  # type: ignore[attr-defined]
                    self._users[key] = user
                    changed = True
            if changed:
                self._save()

    def add(self, user: UserAccount) -> None:
        with self._lock:
            key = user.username.casefold()
            email = user.email.strip().casefold()
            if key in self._users:
                raise ValueError("An account with this email or username already exists.")
            if email and any(u.email.strip().casefold() == email for u in self._users.values()):
                raise ValueError("An account with this email or username already exists.")
            if self.backend is not None:
                self.backend.insert_user(user.to_record())  # type: ignore[attr-defined]
            self._users[key] = user
            self._save()

    def set_password(self, identifier: str, new_password: str) -> UserAccount:
        """Replace the password hash of an existing account (by username or email)."""
        user = self.find(identifier)
        if user is None:
            raise ValueError("account not found")
        validate_new_account(user.username, user.email, new_password)
        updated = UserAccount(
            username=user.username, tenant_id=user.tenant_id, role=user.role,
            password_hash=hash_password(new_password), email=user.email,
        )
        with self._lock:
            if self.backend is not None:
                self.backend.upsert_user(updated.to_record())  # type: ignore[attr-defined]
            self._users[user.username.casefold()] = updated
            self._save()
        return updated

    def find(self, identifier: str) -> Optional[UserAccount]:
        """Find by username or email, case-insensitive."""
        key = " ".join(str(identifier or "").split()).casefold()
        if not key:
            return None
        with self._lock:
            direct = self._users.get(key)
            if direct is not None:
                return direct
            for user in self._users.values():
                if user.email and user.email.casefold() == key:
                    return user
        return None

    def all(self) -> list[UserAccount]:
        with self._lock:
            return list(self._users.values())

    def count(self) -> int:
        with self._lock:
            return len(self._users)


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
