"""Optional PostgreSQL (Supabase) backend for the control plane.

When ``BREEZY_DATABASE_URL`` is set, accounts, broker connections and risk
policies are stored in PostgreSQL so they survive restarts and work across
instances. Without it the bot falls back to local files.

Security notes:
- The server connects with the database owner role over TLS (``sslmode=require``).
- Tables live in the ``public`` schema with a ``breezy_`` prefix, have row level
  security enabled and no permissive policies, and have all privileges revoked
  from ``anon`` and ``authenticated``. The publishable (client) key therefore
  cannot read or write them.
- Broker secrets are stored only after encryption with ``BREEZY_MASTER_KEY``;
  the database never sees plaintext keys.
- Queries are parameterised; one connection is serialised by a lock and
  reconnected once on a dropped connection.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable, Optional, TypeVar

T = TypeVar("T")

_TABLES = ("breezy_users", "breezy_connections", "breezy_risk_policies")

_SCHEMA_SQL = (
    """
    create table if not exists public.breezy_users (
        username_key text primary key,
        username text not null,
        email text not null default '',
        email_key text,
        tenant_id text not null,
        role text not null,
        password_hash text not null,
        created_at timestamptz not null default now()
    )
    """,
    """
    create unique index if not exists breezy_users_email_key_idx
        on public.breezy_users (email_key) where email_key is not null
    """,
    """
    create table if not exists public.breezy_connections (
        connection_id text primary key,
        tenant_id text not null,
        venue text not null,
        api_key_masked text not null,
        api_secret_masked text not null,
        permissions jsonb not null,
        sealed jsonb not null,
        label text not null default '',
        sandbox boolean not null default true,
        has_passphrase boolean not null default false,
        created_at timestamptz not null default now()
    )
    """,
    """
    create index if not exists breezy_connections_tenant_idx
        on public.breezy_connections (tenant_id)
    """,
    """
    create table if not exists public.breezy_risk_policies (
        tenant_id text primary key,
        policy jsonb not null,
        updated_at timestamptz not null default now()
    )
    """,
)


def _normalize_dsn(dsn: str) -> str:
    dsn = str(dsn or "").strip()
    if not dsn:
        raise ValueError("database URL is empty")
    if dsn.startswith("postgresql://") or dsn.startswith("postgres://"):
        if "sslmode=" not in dsn:
            dsn += ("&" if "?" in dsn else "?") + "sslmode=require"
    return dsn


def _record(cursor: Any, row: tuple) -> dict[str, Any]:
    cols = [d.name for d in cursor.description]
    return dict(zip(cols, row))


class PostgresBackend:
    """Small synchronous store for the three control-plane tables."""

    def __init__(self, dsn: str) -> None:
        self._dsn = _normalize_dsn(dsn)
        self._lock = threading.RLock()
        self._conn: Any = None

    # -- connection handling ------------------------------------------------
    def _connect(self) -> Any:
        try:
            import psycopg  # noqa: PLC0415 - optional dependency
        except ImportError as exc:  # pragma: no cover - dependency is in the api extra
            raise RuntimeError(
                "psycopg is required for BREEZY_DATABASE_URL; install breezy-bot[api]"
            ) from exc
        # prepare_threshold=None: required for transaction-mode poolers.
        return psycopg.connect(
            self._dsn, connect_timeout=10, prepare_threshold=None, autocommit=True
        )

    def _run(self, fn: Callable[[Any], T]) -> T:
        try:
            import psycopg  # noqa: PLC0415
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError("psycopg is not installed") from exc
        with self._lock:
            last: Optional[BaseException] = None
            for _attempt in (1, 2):
                try:
                    if self._conn is None or self._conn.closed:
                        self._conn = self._connect()
                    with self._conn.cursor() as cur:
                        return fn(cur)
                except (psycopg.OperationalError, psycopg.InterfaceError) as exc:
                    last = exc
                    self.close()
            raise RuntimeError(f"database connection failed: {type(last).__name__}") from last

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                except Exception:  # noqa: BLE001 - closing is best effort
                    pass
                self._conn = None

    def ping(self) -> bool:
        try:
            return self._run(lambda cur: cur.execute("select 1").fetchone()[0] == 1)
        except Exception:  # noqa: BLE001 - health check must not raise
            return False

    # -- schema -------------------------------------------------------------
    def init_schema(self, attempts: int = 3) -> None:
        """Create the tables if missing and lock them down. Safe to call on every start."""
        last: Optional[BaseException] = None
        for attempt in range(attempts):
            try:
                def apply(cur: Any) -> None:
                    for stmt in _SCHEMA_SQL:
                        cur.execute(stmt)
                    for table in _TABLES:
                        cur.execute(f"alter table public.{table} enable row level security")
                        cur.execute(
                            f"revoke all on table public.{table} from anon, authenticated"
                        )
                self._run(apply)
                return
            except Exception as exc:  # noqa: BLE001 - retry startup connection
                last = exc
                if attempt + 1 < attempts:
                    time.sleep(1.0)
        raise RuntimeError(f"could not prepare the database schema: {type(last).__name__}: {last}")

    # -- users --------------------------------------------------------------
    def load_users(self) -> list[dict[str, Any]]:
        def run(cur: Any) -> list[dict[str, Any]]:
            cur.execute(
                "select username, email, tenant_id, role, password_hash "
                "from public.breezy_users order by created_at, username_key"
            )
            return [_record(cur, row) for row in cur.fetchall()]
        return self._run(run)

    def insert_user(self, rec: dict[str, Any]) -> None:
        import psycopg  # noqa: PLC0415

        email = str(rec.get("email") or "").strip().lower()

        def run(cur: Any) -> None:
            cur.execute(
                "insert into public.breezy_users "
                "(username_key, username, email, email_key, tenant_id, role, password_hash) "
                "values (%s, %s, %s, %s, %s, %s, %s)",
                (
                    str(rec["username"]).casefold(), rec["username"], email,
                    email or None, rec["tenant_id"], rec["role"], rec["password_hash"],
                ),
            )
        try:
            self._run(run)
        except psycopg.errors.UniqueViolation as exc:
            raise ValueError("An account with this email or username already exists.") from exc

    def upsert_user(self, rec: dict[str, Any]) -> None:
        email = str(rec.get("email") or "").strip().lower()

        def run(cur: Any) -> None:
            cur.execute(
                "insert into public.breezy_users "
                "(username_key, username, email, email_key, tenant_id, role, password_hash) "
                "values (%s, %s, %s, %s, %s, %s, %s) "
                "on conflict (username_key) do update set "
                "username = excluded.username, email = excluded.email, "
                "email_key = excluded.email_key, tenant_id = excluded.tenant_id, "
                "role = excluded.role, password_hash = excluded.password_hash",
                (
                    str(rec["username"]).casefold(), rec["username"], email,
                    email or None, rec["tenant_id"], rec["role"], rec["password_hash"],
                ),
            )
        self._run(run)

    # -- connections --------------------------------------------------------
    def load_connections(self) -> list[dict[str, Any]]:
        def run(cur: Any) -> list[dict[str, Any]]:
            cur.execute(
                "select connection_id, tenant_id, venue, api_key_masked, api_secret_masked, "
                "permissions, sealed, label, sandbox, has_passphrase "
                "from public.breezy_connections order by created_at"
            )
            return [_record(cur, row) for row in cur.fetchall()]
        return self._run(run)

    def save_connection(self, rec: dict[str, Any]) -> None:
        import json  # noqa: PLC0415

        def run(cur: Any) -> None:
            cur.execute(
                "insert into public.breezy_connections "
                "(connection_id, tenant_id, venue, api_key_masked, api_secret_masked, "
                " permissions, sealed, label, sandbox, has_passphrase) "
                "values (%s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s, %s, %s) "
                "on conflict (connection_id) do nothing",
                (
                    rec["connection_id"], rec["tenant_id"], rec["venue"],
                    rec["api_key_masked"], rec["api_secret_masked"],
                    json.dumps(list(rec.get("permissions") or [])),
                    json.dumps(dict(rec.get("sealed") or {})),
                    str(rec.get("label") or ""), bool(rec.get("sandbox", True)),
                    bool(rec.get("has_passphrase", False)),
                ),
            )
        self._run(run)

    def delete_connection(self, tenant_id: str, connection_id: str) -> bool:
        def run(cur: Any) -> bool:
            cur.execute(
                "delete from public.breezy_connections "
                "where tenant_id = %s and connection_id = %s",
                (tenant_id, connection_id),
            )
            return cur.rowcount > 0
        return self._run(run)

    # -- risk policies ------------------------------------------------------
    def load_policies(self) -> list[dict[str, Any]]:
        def run(cur: Any) -> list[dict[str, Any]]:
            cur.execute("select tenant_id, policy from public.breezy_risk_policies")
            return [_record(cur, row) for row in cur.fetchall()]
        return self._run(run)

    def save_policy(self, tenant_id: str, policy: dict[str, Any]) -> None:
        import json  # noqa: PLC0415

        def run(cur: Any) -> None:
            cur.execute(
                "insert into public.breezy_risk_policies (tenant_id, policy, updated_at) "
                "values (%s, %s::jsonb, now()) "
                "on conflict (tenant_id) do update set "
                "policy = excluded.policy, updated_at = now()",
                (tenant_id, json.dumps(policy)),
            )
        self._run(run)
