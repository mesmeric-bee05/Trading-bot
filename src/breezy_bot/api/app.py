"""FastAPI control plane.

Security properties enforced here:
- Tenant id and role come only from the signed session token, never from input.
- Every object lookup is scoped by tenant id (object-level authorization).
- Role permissions are checked on every route.
- API keys with withdrawal/transfer rights are rejected at onboarding.
- Secrets are returned masked, never in full, and never logged.
- Login, sign-up and API requests are rate limited; responses carry security headers.
- Self-service accounts each get their own private workspace (tenant).
"""

from __future__ import annotations

import math
import os
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal, Optional

from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel, Field, field_validator

from .. import __version__
from ..backtest.engine import BacktestConfig, run_backtest
from ..backtest.report import backtest_report_csv
from ..backtest.validate import TrialRegistry, run_promotion_validation
from ..cli import PARAM_GRIDS, SENSITIVITY_GRIDS, validate_window_defaults
from ..config import RiskPolicy
from ..connectors.resilience import TokenBucket
from ..connectors.verify import verify_adapter
from ..marketdata import (
    candles_to_csv, check_candle_quality, load_candles_csv, synthetic_candles,
)
from ..marketdata_live import fetch_ohlcv_candles, fetch_order_book
from ..observability import Metrics
from ..runtime import PaperTradingEngine
from ..security.rbac import Role, has_permission
from ..strategy import STRATEGIES, make_strategy
from .assistant import answer_question, provider_status
from .auth import (
    AuthService, Session, UserAccount, UserStore, new_tenant_id,
    validate_new_account, verify_password,
)
from .mailer import email_configured, send_reset_email
from .service import ControlPlane

STATIC_DIR = Path(__file__).parent / "static"
DASHBOARD_HTML = STATIC_DIR / "dashboard.html"

PERIODS: dict[str, float] = {"1h": 8760.0, "4h": 2190.0, "1d": 365.0}
SCAN_SYMBOLS: list[str] = [
    "BTC/USDT", "ETH/USDT", "SOL/USDT", "XRP/USDT", "DOGE/USDT",
    "ADA/USDT", "AVAX/USDT", "LINK/USDT", "LTC/USDT", "DOT/USDT",
]


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=254)
    password: str = Field(min_length=1, max_length=256)


class RegisterRequest(BaseModel):
    username: str = Field(min_length=1, max_length=256)
    email: str = Field(min_length=1, max_length=256)
    password: str = Field(min_length=1, max_length=256)


class ConnectionRequest(BaseModel):
    venue: str = Field(min_length=1, max_length=32)
    api_key: str = Field(min_length=4, max_length=256)
    api_secret: str = Field(min_length=4, max_length=256)
    permissions: list[str] = Field(min_length=1, max_length=32)
    passphrase: Optional[str] = Field(default=None, max_length=256)
    label: str = Field(default="", max_length=60)
    sandbox: bool = True

    @field_validator("venue")
    @classmethod
    def _venue_ok(cls, v: str) -> str:
        if not v.replace("_", "").replace("-", "").isalnum():
            raise ValueError("invalid venue")
        return v.lower()


class VerifyRequest(BaseModel):
    symbol: str = Field(default="BTC/USDT", max_length=32)


class KillTriggerRequest(BaseModel):
    reason: str = Field(min_length=3, max_length=300)
    scope: str = "GLOBAL"
    target: Optional[str] = None


class KillResetRequest(BaseModel):
    reason: str = Field(default="", max_length=300)


class BacktestRequest(BaseModel):
    strategy: str
    params: dict[str, Any] = Field(default_factory=dict)
    bars: int = Field(default=1500, ge=300, le=5000)
    seed: int = 42
    source: Literal["synthetic", "live"] = "synthetic"
    venue: str = Field(default="okx", max_length=32)
    symbol: str = Field(default="BTC/USDT", max_length=32)
    interval: str = Field(default="1h", max_length=8)


class PaperRequest(BaseModel):
    strategy: str
    params: dict[str, Any] = Field(default_factory=dict)
    bars: int = Field(default=1500, ge=300, le=5000)
    seed: int = 42
    source: Literal["synthetic", "live"] = "synthetic"
    venue: str = Field(default="okx", max_length=32)
    symbol: str = Field(default="BTC/USDT", max_length=32)
    interval: str = Field(default="1h", max_length=8)
    starting_cash: Decimal = Field(default=Decimal("10000"), gt=0, le=Decimal("10000000"))
    use_order_book: bool = False


class MarketScanRequest(BaseModel):
    strategy: str = "regime_trend"
    params: dict[str, Any] = Field(default_factory=dict)
    venue: str = Field(default="okx", max_length=32)
    interval: Literal["1h", "1d"] = "1d"
    bars: int = Field(default=2500, ge=1000, le=5000)
    symbols: Optional[list[str]] = Field(default=None, max_length=12)
    starting_cash: Decimal = Field(default=Decimal("10000"), gt=0, le=Decimal("10000000"))


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=1, max_length=256)


class ForgotPasswordRequest(BaseModel):
    identifier: str = Field(min_length=2, max_length=256)


class ResetPasswordRequest(BaseModel):
    token: str = Field(min_length=10, max_length=256)
    new_password: str = Field(min_length=1, max_length=256)


class AssistantRequest(BaseModel):
    question: str = Field(min_length=2, max_length=1000)
    context: dict[str, Any] = Field(default_factory=dict)


@dataclass
class RequestContext:
    session: Session
    client_ip: str


def _finite(v: Any) -> Optional[float]:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _curve_points(curve: list[tuple], max_points: int = 400) -> list[dict[str, Any]]:
    if not curve:
        return []
    step = max(1, len(curve) // max_points)
    points = [{"t": ts.isoformat(), "v": float(eq)} for ts, eq in curve[::step]]
    if points and points[-1]["t"] != curve[-1][0].isoformat():
        points.append({"t": curve[-1][0].isoformat(), "v": float(curve[-1][1])})
    return points


def _load_candles(source: str, venue: str, symbol: str, interval: str, bars: int,
                  seed: int) -> tuple[list, Any]:
    if source == "live":
        candles = fetch_ohlcv_candles(symbol, interval, bars, venue=venue)
        note = (
            f"Historical simulation on real public candles from {venue}. "
            "A backtest tests a hypothesis on past data. It is not a forecast or evidence of profit."
        )
    else:
        candles = synthetic_candles(symbol=symbol, n=bars, seed=seed)
        note = "Historical simulation on synthetic data. Not a forecast or evidence of profit."
    return candles, note


def _scan_candles(data_dir: str, venue: str, symbol: str, interval: str,
                  bars: int) -> tuple[list, str]:
    """Use a saved CSV when one is present; otherwise fetch public candles and save them."""
    path = Path(data_dir) / "market" / f"{venue}_{symbol.replace('/', '')}_{interval}.csv"
    if path.exists():
        try:
            cached = load_candles_csv(path, symbol=symbol)
            if len(cached) >= 950:
                return cached[-bars:], "saved CSV"
        except Exception:  # noqa: BLE001 - unreadable cache falls back to public data
            pass
    candles = fetch_ohlcv_candles(symbol=symbol, timeframe=interval, bars=bars, venue=venue)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        candles_to_csv(candles, path)
    except OSError:  # pragma: no cover - cache write is best effort
        pass
    return candles[-bars:], "public data"


def build_app(
    *,
    master_key: str,
    api_secret: str,
    users: list[UserAccount],
    data_dir: str = "data",
    metrics: Optional[Metrics] = None,
    database_url: Optional[str] = None,
) -> FastAPI:
    db = None
    if database_url:
        from .pgstore import PostgresBackend
        db = PostgresBackend(database_url)
        db.init_schema()
    plane = ControlPlane(master_key=master_key, data_dir=data_dir, backend=db)
    auth = AuthService(api_secret)
    app_metrics = metrics or plane.metrics
    store = UserStore(Path(data_dir) / "users.json", backend=db)
    store.seed(users)
    login_limiter: dict[str, TokenBucket] = {}
    register_limiter: dict[str, TokenBucket] = {}
    forgot_limiter: dict[str, TokenBucket] = {}
    api_limiter: dict[str, TokenBucket] = {}

    # API docs are off by default: the live schema is not public on a deployed server.
    # Set BREEZY_ENABLE_DOCS=1 for local API exploration.
    docs_on = os.environ.get("BREEZY_ENABLE_DOCS", "").strip().lower() in {"1", "true", "yes"}
    app = FastAPI(
        title="Breezy Trading Bot Control Plane", version=__version__,
        docs_url="/docs" if docs_on else None, redoc_url=None,
        openapi_url="/openapi.json" if docs_on else None,
    )
    app.state.plane = plane
    app.state.auth = auth
    app.state.metrics = app_metrics
    app.state.users = store

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
        return response

    def client_ip(request: Request) -> str:
        return request.client.host if request.client else "unknown"

    def get_ctx(request: Request) -> RequestContext:
        auth_header = request.headers.get("authorization", "")
        if not auth_header.lower().startswith("bearer "):
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing bearer token")
        token = auth_header[7:].strip()
        session = auth.verify(token)
        if session is None:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid or expired token")
        ip = client_ip(request)
        key = f"{session.tenant_id}:{session.username}"
        bucket = api_limiter.setdefault(key, TokenBucket(rate=120 / 60.0, capacity=120))
        if not bucket.try_acquire():
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "rate limit exceeded")
        return RequestContext(session=session, client_ip=ip)

    def require(ctx: RequestContext, permission: str) -> None:
        if not has_permission(ctx.session.role, permission):
            plane.audit(ctx.session.tenant_id).record(
                "authorization_denied",
                {"username": ctx.session.username, "permission": permission,
                 "role": ctx.session.role.value},
                tenant_id=ctx.session.tenant_id, actor=ctx.session.username,
            )
            raise HTTPException(status.HTTP_403_FORBIDDEN, "forbidden")

    # -- dashboard & health ------------------------------------------------
    @app.get("/", include_in_schema=False)
    def dashboard() -> FileResponse:
        return FileResponse(DASHBOARD_HTML, media_type="text/html; charset=utf-8")

    @app.get("/assets/dashboard.css", include_in_schema=False)
    def dashboard_css() -> FileResponse:
        return FileResponse(STATIC_DIR / "dashboard.css", media_type="text/css; charset=utf-8")

    @app.get("/assets/dashboard.js", include_in_schema=False)
    def dashboard_js() -> FileResponse:
        return FileResponse(STATIC_DIR / "dashboard.js",
                            media_type="application/javascript; charset=utf-8")

    @app.get("/assets/dashboard2.js", include_in_schema=False)
    def dashboard_js2() -> FileResponse:
        return FileResponse(STATIC_DIR / "dashboard2.js",
                            media_type="application/javascript; charset=utf-8")

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__,
                "storage": "supabase-postgres" if db is not None else "local-files"}


    @app.get("/metrics")
    def metrics_endpoint(ctx: RequestContext = Depends(get_ctx)):
        require(ctx, "audit:read")
        return PlainTextResponse(app_metrics.render_prometheus(),
                                 media_type="text/plain; version=0.0.4")

    # -- auth --------------------------------------------------------------
    @app.post("/api/v1/auth/login")
    def login(req: LoginRequest, request: Request) -> dict[str, Any]:
        ip = client_ip(request)
        bucket = login_limiter.setdefault(ip, TokenBucket(rate=10 / 60.0, capacity=10))
        if not bucket.try_acquire():
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "too many login attempts")
        user = store.find(req.username)
        if user is None or not verify_password(req.password, user.password_hash):
            app_metrics.inc("auth_failures_total")
            # Uniform error to avoid username enumeration.
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid credentials")
        token = auth.issue(user)
        plane.audit(user.tenant_id).record("login", {"username": user.username},
                                           tenant_id=user.tenant_id, actor=user.username)
        return {"access_token": token, "token_type": "bearer", "expires_in": auth.ttl}

    @app.post("/api/v1/auth/register", status_code=201)
    def register(req: RegisterRequest, request: Request) -> dict[str, Any]:
        ip = client_ip(request)
        bucket = register_limiter.setdefault(ip, TokenBucket(rate=10 / 600.0, capacity=10))
        if not bucket.try_acquire():
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS,
                                "too many sign-up attempts; try again later")
        try:
            username, email, password = validate_new_account(req.username, req.email, req.password)
        except ValueError as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
        try:
            user = UserAccount.create(username, new_tenant_id(), Role.ADMIN.value, password,
                                      email=email)
            store.add(user)
        except ValueError as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
        token = auth.issue(user)
        plane.audit(user.tenant_id).record(
            "account_created", {"username": user.username, "email": user.email},
            tenant_id=user.tenant_id, actor=user.username,
        )
        app_metrics.inc("accounts_created_total")
        return {"access_token": token, "token_type": "bearer", "expires_in": auth.ttl}

    @app.post("/api/v1/auth/forgot")
    def forgot_password(req: ForgotPasswordRequest, request: Request) -> dict[str, Any]:
        """Email a one-time reset link. The reply is the same for every address."""
        ip = client_ip(request)
        bucket = forgot_limiter.setdefault(ip, TokenBucket(rate=10 / 600.0, capacity=10))
        if not bucket.try_acquire():
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS,
                                "too many reset requests; try again later")
        generic = "If an account matches that email, a reset link is on its way. Check your inbox and spam folder."
        if not email_configured():
            return {"sent": False, "delivery": "not_configured",
                    "message": "Email sending is not set up on this server yet. "
                               "Sign in and use Account > Change password, or ask the admin to run breezy set-password."}
        token = store.create_reset_token(req.identifier.strip())
        if token is not None:
            user = store.find(req.identifier.strip())
            base = os.environ.get("BREEZY_PUBLIC_URL", "").strip() or str(request.base_url).rstrip("/")
            link = f"{base}/?reset={token}"
            try:
                send_reset_email(user.email, user.username, link)  # type: ignore[union-attr]
            except Exception as exc:  # noqa: BLE001 - mail server failure must not leak user data
                plane.audit(user.tenant_id).record(  # type: ignore[union-attr]
                    "password_reset_email_failed", {"error": type(exc).__name__},
                    tenant_id=user.tenant_id, actor=user.username,  # type: ignore[union-attr]
                )
        return {"sent": True, "delivery": "email", "message": generic}

    @app.post("/api/v1/auth/reset")
    def reset_password(req: ResetPasswordRequest) -> dict[str, Any]:
        """Set a new password from a one-time reset link token."""
        try:
            username = store.reset_password_with_token(req.token, req.new_password)
        except ValueError as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
        user = store.find(username)
        if user is not None:
            plane.audit(user.tenant_id).record(
                "password_reset", {"username": user.username},
                tenant_id=user.tenant_id, actor=user.username,
            )
        return {"reset": True, "message": "Password changed. Sign in with your new password."}

    @app.get("/api/v1/me")
    def me(ctx: RequestContext = Depends(get_ctx)) -> dict[str, str]:
        user = store.find(ctx.session.username)
        body = {"username": ctx.session.username, "tenant_id": ctx.session.tenant_id,
                "role": ctx.session.role.value}
        if user is not None and user.email:
            body["email"] = user.email
        return body

    @app.post("/api/v1/me/password")
    def change_password(req: ChangePasswordRequest,
                        ctx: RequestContext = Depends(get_ctx)) -> dict[str, Any]:
        """Change the signed-in user's own password. Needs the current password."""
        user = store.find(ctx.session.username)
        if user is None or not verify_password(req.current_password, user.password_hash):
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Current password is wrong.")
        try:
            updated = store.set_password(user.username, req.new_password)
        except ValueError as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
        plane.audit(user.tenant_id).record(
            "password_changed", {"username": user.username},
            tenant_id=user.tenant_id, actor=user.username,
        )
        token = auth.issue(updated)
        return {"changed": True, "access_token": token, "token_type": "bearer",
                "expires_in": auth.ttl}

    # -- connections -------------------------------------------------------
    @app.post("/api/v1/connections", status_code=201)
    def create_connection(req: ConnectionRequest, ctx: RequestContext = Depends(get_ctx)):
        require(ctx, "connections:write")
        try:
            conn = plane.add_connection(
                ctx.session.tenant_id, req.venue, req.api_key, req.api_secret,
                req.permissions, actor=ctx.session.username, passphrase=req.passphrase,
                label=req.label, sandbox=req.sandbox,
            )
        except ValueError as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
        return conn.public()

    @app.get("/api/v1/connections")
    def list_connections(ctx: RequestContext = Depends(get_ctx)):
        require(ctx, "connections:read")
        return [c.public() for c in plane.list_connections(ctx.session.tenant_id)]

    @app.post("/api/v1/connections/{connection_id}/verify")
    def verify_connection(connection_id: str, req: Optional[VerifyRequest] = None,
                          ctx: RequestContext = Depends(get_ctx)):
        """Run the adapter check on the venue demo/testnet with the saved keys.

        Only a small post-only limit order is placed and then cancelled. The keys are
        decrypted in memory, never returned, and never written to the audit log.
        """
        require(ctx, "deployments:write")
        tid = ctx.session.tenant_id
        conn = plane.get_connection(tid, connection_id)
        if conn is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
        try:
            api_key = plane.decrypt_secret(tid, connection_id, "api_key")
            api_secret = plane.decrypt_secret(tid, connection_id, "api_secret")
            passphrase = (plane.decrypt_secret(tid, connection_id, "passphrase")
                          if conn.has_passphrase else None)
        except (KeyError, ValueError) as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST,
                                "stored connection could not be decrypted") from exc
        if conn.venue == "okx" and not passphrase:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                "OKX API keys need a passphrase. Delete this connection and add it again "
                "with the passphrase.",
            )
        symbol = (req.symbol if req is not None else "BTC/USDT").strip() or "BTC/USDT"
        try:
            rep = verify_adapter(
                venue=conn.venue, symbol=symbol, sandbox=True,
                api_key=api_key, api_secret=api_secret, password=passphrase,
            )
        except Exception as exc:  # noqa: BLE001 - network or venue failure
            plane.audit(tid).record(
                "adapter_verified",
                {"connection_id": connection_id, "venue": conn.venue, "ok": False},
                tenant_id=tid, actor=ctx.session.username,
            )
            raise HTTPException(status.HTTP_502_BAD_GATEWAY,
                                f"adapter check failed: {type(exc).__name__}") from exc
        plane.audit(tid).record(
            "adapter_verified",
            {"connection_id": connection_id, "venue": conn.venue, "ok": rep.ok,
             "order_cycle_tested": rep.order_cycle_tested},
            tenant_id=tid, actor=ctx.session.username,
        )
        return rep.to_dict()

    @app.get("/api/v1/connections/{connection_id}")
    def get_connection(connection_id: str, ctx: RequestContext = Depends(get_ctx)):
        require(ctx, "connections:read")
        conn = plane.get_connection(ctx.session.tenant_id, connection_id)
        if conn is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
        return conn.public()

    @app.delete("/api/v1/connections/{connection_id}")
    def delete_connection(connection_id: str, ctx: RequestContext = Depends(get_ctx)):
        require(ctx, "connections:delete")
        if not plane.delete_connection(ctx.session.tenant_id, connection_id, ctx.session.username):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
        return {"deleted": True}

    # -- risk policy -------------------------------------------------------
    @app.get("/api/v1/risk/policy")
    def get_policy(ctx: RequestContext = Depends(get_ctx)):
        require(ctx, "risk:read")
        return plane.risk_policy(ctx.session.tenant_id).model_dump(mode="json")

    @app.put("/api/v1/risk/policy")
    def put_policy(policy: RiskPolicy, ctx: RequestContext = Depends(get_ctx)):
        require(ctx, "risk:write")
        saved = plane.set_risk_policy(ctx.session.tenant_id, policy)
        plane.audit(ctx.session.tenant_id).record(
            "risk_policy_updated", {"policy": saved.model_dump(mode="json")},
            tenant_id=ctx.session.tenant_id, actor=ctx.session.username,
        )
        return saved.model_dump(mode="json")

    # -- kill switch -------------------------------------------------------
    @app.get("/api/v1/killswitch")
    def kill_status(ctx: RequestContext = Depends(get_ctx)):
        require(ctx, "risk:read")
        st = plane.kill_switch(ctx.session.tenant_id).status()
        return st.__dict__

    @app.post("/api/v1/killswitch/trigger")
    def kill_trigger(req: KillTriggerRequest, ctx: RequestContext = Depends(get_ctx)):
        require(ctx, "killswitch:trigger")
        try:
            st = plane.kill_switch(ctx.session.tenant_id).trigger(
                ctx.session.username, req.reason, req.scope, req.target
            )
        except ValueError as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
        plane.audit(ctx.session.tenant_id).record(
            "killswitch_triggered", req.model_dump(), tenant_id=ctx.session.tenant_id,
            actor=ctx.session.username,
        )
        app_metrics.set("kill_switch_active", 1.0)
        return st.__dict__

    @app.post("/api/v1/killswitch/reset")
    def kill_reset(req: KillResetRequest, ctx: RequestContext = Depends(get_ctx)):
        require(ctx, "killswitch:reset")
        st = plane.kill_switch(ctx.session.tenant_id).reset(ctx.session.username, req.reason)
        plane.audit(ctx.session.tenant_id).record(
            "killswitch_reset", {"reason": req.reason}, tenant_id=ctx.session.tenant_id,
            actor=ctx.session.username,
        )
        app_metrics.set("kill_switch_active", 0.0)
        return st.__dict__

    # -- audit -------------------------------------------------------------
    @app.get("/api/v1/audit")
    def audit_entries(limit: int = 100, ctx: RequestContext = Depends(get_ctx)):
        require(ctx, "audit:read")
        limit = max(1, min(limit, 500))
        log = plane.audit(ctx.session.tenant_id)
        ok, bad = log.verify()
        return {"chain_ok": ok, "bad_sequences": bad, "merkle_root": log.merkle(),
                "entries": log.entries(tenant_id=ctx.session.tenant_id, limit=limit)}

    # -- research / strategies --------------------------------------------
    @app.get("/api/v1/strategies")
    def list_strategies(ctx: RequestContext = Depends(get_ctx)):
        require(ctx, "backtests:run")
        return sorted(STRATEGIES)

    @app.post("/api/v1/backtests")
    def run_backtest_api(req: BacktestRequest, ctx: RequestContext = Depends(get_ctx)):
        require(ctx, "backtests:run")
        if req.strategy not in STRATEGIES:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "unknown strategy")
        if req.interval not in PERIODS:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "interval must be 1h, 4h, or 1d")
        venue = req.venue
        try:
            stratum = make_strategy(req.strategy, req.params)
            candles, note = _load_candles(req.source, venue, req.symbol, req.interval,
                                          req.bars, req.seed)
            data_quality = check_candle_quality(candles)
            policy = plane.risk_policy(ctx.session.tenant_id)
            result = run_backtest(stratum, candles,
                                  BacktestConfig(periods_per_year=PERIODS[req.interval],
                                                 risk_policy=policy))
        except (ValueError, KeyError) as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 - venue/network failure
            raise HTTPException(
                status.HTTP_502_BAD_GATEWAY,
                f"market data fetch failed: {type(exc).__name__}",
            ) from exc
        curve = result.equity_curve
        points = _curve_points(curve)
        metrics = {k: (v if not (isinstance(v, float) and not math.isfinite(v)) else None)
                   for k, v in result.metrics.items()}
        source_label = "synthetic" if req.source == "synthetic" else f"live public candles ({venue})"
        report_csv = backtest_report_csv(
            result, strategy=req.strategy, symbol=req.symbol, interval=req.interval,
            bars=len(candles), source=source_label,
            venue=venue if req.source == "live" else "", note=note,
        )
        return {
            "simulated": req.source != "live",
            "source": req.source,
            "venue": venue,
            "symbol": req.symbol,
            "interval": req.interval,
            "data_hash": result.data_hash,
            "start": candles[0].ts.isoformat(),
            "end": candles[-1].ts.isoformat(),
            "data_issues": data_quality.issues[:5],
            "note": note,
            "strategy": req.strategy, "params": req.params, "bars": len(candles),
            "rejected_count": len(result.rejected),
            "warnings": result.warnings,
            "metrics": metrics,
            "equity_curve": points,
            "report_csv": report_csv,
        }

    # -- public order book (read-only market data) -------------------------
    @app.get("/api/v1/market/orderbook")
    def market_orderbook(venue: str = "okx", symbol: str = "BTC/USDT", limit: int = 20,
                         ctx: RequestContext = Depends(get_ctx)):
        require(ctx, "backtests:run")
        if len(symbol) > 32 or not (3 <= len(symbol) <= 32 and "/" in symbol
                                    and all(ch.isalnum() or ch in "/-_." for ch in symbol)):
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "invalid symbol")
        if not venue.replace("_", "").replace("-", "").isalnum() or len(venue) > 32:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "invalid venue")
        try:
            book = fetch_order_book(symbol, venue=venue.lower(), limit=limit)
        except ValueError as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 - venue or network failure
            raise HTTPException(
                status.HTTP_502_BAD_GATEWAY,
                f"order book fetch failed: {type(exc).__name__}",
            ) from exc
        bids, asks = book["bids"], book["asks"]
        best_bid, best_ask = bids[0][0], asks[0][0]
        mid = (best_bid + best_ask) / 2.0
        spread = best_ask - best_bid
        return {
            "venue": book["venue"], "symbol": book["symbol"],
            "timestamp": book["timestamp"], "bids": bids, "asks": asks,
            "best_bid": best_bid, "best_ask": best_ask,
            "mid": mid, "spread": spread,
            "spread_pct": (spread / mid * 100.0) if mid else None,
            "note": ("Public spot order book (read-only market data). No order is placed. "
                     "Depth is the top levels only and may change quickly."),
        }

    # -- paper trading -----------------------------------------------------
    @app.post("/api/v1/paper/run")
    def run_paper_api(req: PaperRequest, ctx: RequestContext = Depends(get_ctx)):
        require(ctx, "backtests:run")
        if req.strategy not in STRATEGIES:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "unknown strategy")
        if req.interval not in PERIODS:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "interval must be 1h, 4h, or 1d")
        try:
            candles, _note = _load_candles(req.source, req.venue, req.symbol, req.interval,
                                           req.bars, req.seed)
            strat = make_strategy(req.strategy, req.params)
            policy = plane.risk_policy(ctx.session.tenant_id)
            audit = plane.audit(ctx.session.tenant_id)
            from ..connectors.paper import PaperExchange
            connector = PaperExchange(starting_cash=req.starting_cash)
            book_used = None
            if req.use_order_book:
                live = fetch_order_book(req.symbol, venue=req.venue, limit=5)
                connector.set_live_book(req.symbol, Decimal(str(live["bids"][0][0])),
                                        Decimal(str(live["asks"][0][0])))
                book_used = {"bid": live["bids"][0][0], "ask": live["asks"][0][0],
                             "venue": live["venue"], "symbol": live["symbol"]}
            engine = PaperTradingEngine(strat, policy, starting_cash=req.starting_cash,
                                        connector=connector, audit=audit)
            result = engine.run(candles)
        except (ValueError, KeyError) as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 - venue/network failure
            raise HTTPException(
                status.HTTP_502_BAD_GATEWAY,
                f"market data fetch failed: {type(exc).__name__}",
            ) from exc
        ending = engine.account.equity()
        total_return = float(ending / req.starting_cash - Decimal("1"))
        fills = [
            {"ts": f.ts.isoformat(), "symbol": f.symbol, "side": f.side.value,
             "qty": float(f.qty), "price": float(f.price), "fee": float(f.fee),
             "liquidity": f.liquidity}
            for f in result.fills[:200]
        ]
        reasons = Counter(str(r.get("reason") or "UNKNOWN") for r in result.rejected)
        positions = {k: float(v) for k, v in engine.account.positions.items() if abs(v) > 0}
        recon = result.reconciliation
        audit_ok, _bad = audit.verify()
        body = {
            "strategy": req.strategy, "params": req.params,
            "source": req.source, "venue": req.venue,
            "symbol": req.symbol, "interval": req.interval, "bars": len(candles),
            "start": candles[0].ts.isoformat(), "end": candles[-1].ts.isoformat(),
            "starting_cash": float(req.starting_cash),
            "ending_equity": float(ending),
            "total_return": total_return,
            "realized_pnl": float(engine.account.realized_pnl),
            "fees_paid": float(engine.account.fees_paid),
            "fills_count": len(result.fills),
            "fills": fills,
            "rejected_count": len(result.rejected),
            "rejected_reasons": [{"reason": k, "count": v} for k, v in reasons.most_common(10)],
            "positions": positions,
            "equity_curve": _curve_points(list(result.equity_curve)),
            "reconciliation": {"ok": bool(recon.ok), "message": recon.message} if recon else None,
            "audit_chain_ok": bool(audit_ok),
            "order_book": book_used,
            "note": (
                "Paper trading uses the same risk engine and order manager as the live path, "
                "with a simulated venue (spread, fees, slippage). "
                + ("Taker fills use the current live best bid / best ask from the order book "
                   "plus slippage. " if book_used else "")
                + "A simulation is not a forecast or evidence of profit. Live trading is off."
            ),
        }
        plane.audit(ctx.session.tenant_id).record(
            "paper_run",
            {"strategy": req.strategy, "symbol": req.symbol, "interval": req.interval,
             "bars": len(candles), "fills": len(result.fills),
             "rejected": len(result.rejected)},
            tenant_id=ctx.session.tenant_id, actor=ctx.session.username,
        )
        return body

    # -- all-markets scan (backtest + promotion gate per market) ------------
    @app.post("/api/v1/markets/scan")
    def scan_markets_api(req: MarketScanRequest, ctx: RequestContext = Depends(get_ctx)):
        require(ctx, "backtests:run")
        if req.strategy not in STRATEGIES or req.strategy not in PARAM_GRIDS:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "unknown strategy")
        symbols = [s.strip() for s in (req.symbols or SCAN_SYMBOLS) if s.strip()]
        if not symbols:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "no symbols")
        if len(symbols) > 12:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "at most 12 symbols per scan")
        for s in symbols:
            if not (3 <= len(s) <= 32 and "/" in s
                    and all(ch.isalnum() or ch in "/-_." for ch in s)):
                raise HTTPException(status.HTTP_400_BAD_REQUEST, f"invalid symbol: {s}")
        tid = ctx.session.tenant_id
        policy = plane.risk_policy(tid)
        config = BacktestConfig(starting_cash=req.starting_cash,
                                periods_per_year=PERIODS[req.interval], risk_policy=policy)
        train_bars, test_bars, purge_bars = validate_window_defaults(req.interval)
        registry = TrialRegistry(Path(data_dir) / "trials.jsonl")
        grid = PARAM_GRIDS[req.strategy]
        sens_grid = SENSITIVITY_GRIDS[req.strategy]
        started = time.time()

        def run_one(symbol: str) -> dict[str, Any]:
            try:
                candles, origin = _scan_candles(data_dir, req.venue, symbol, req.interval,
                                                req.bars)
                need = train_bars + test_bars + purge_bars
                if len(candles) < need:
                    return {"symbol": symbol, "ok": False,
                            "error": f"need at least {need} bars; got {len(candles)}"}
                full = run_backtest(make_strategy(req.strategy, req.params), candles, config)
                out = run_promotion_validation(
                    req.strategy, candles, grid, sens_grid, config=config,
                    train_bars=train_bars, test_bars=test_bars, purge_bars=purge_bars,
                    registry=registry, registry_tag="dashboard_scan",
                )
                wf = out["walk_forward"]
                gate = out["gate"]
                checks = gate.checks
                failed = [c.name for c in checks if not c.passed]
                return {
                    "symbol": symbol, "ok": True, "bars": len(candles), "origin": origin,
                    "start": candles[0].ts.isoformat(), "end": candles[-1].ts.isoformat(),
                    "data_hash": full.data_hash[:16],
                    "full_return": _finite(full.metrics.get("total_return")),
                    "full_sharpe": _finite(full.metrics.get("sharpe")),
                    "full_max_drawdown": _finite(full.metrics.get("max_drawdown")),
                    "full_trades": int(full.metrics.get("total_trades", 0) or 0),
                    "rejected_count": len(full.rejected),
                    "windows": wf.windows_tested,
                    "oos_return": _finite(wf.oos_metrics.get("total_return")),
                    "oos_sharpe": _finite(wf.oos_sharpe_median),
                    "oos_trades": int(wf.oos_metrics.get("total_trades", 0) or 0),
                    "oos_to_is_ratio": _finite(wf.oos_to_is_ratio),
                    "worst_drawdown_pct": _finite(wf.worst_window_drawdown * 100),
                    "psr": _finite(out["psr"]),
                    "dsr": _finite(out["dsr"]["dsr"]),
                    "stability": _finite(out["sensitivity"]["degradation"]),
                    "stressed_return": _finite(out["stressed"].metrics.get("total_return")),
                    "gate_passed": bool(gate.passed),
                    "gate_score": f"{len(checks) - len(failed)}/{len(checks)}",
                    "gate_passed_count": len(checks) - len(failed),
                    "gate_total": len(checks),
                    "failed_checks": failed, "verdict": gate.verdict,
                }
            except Exception as exc:  # noqa: BLE001 - one market must not fail the scan
                return {"symbol": symbol, "ok": False,
                        "error": f"{type(exc).__name__}: {str(exc)[:160]}"}

        workers = max(1, min(5, len(symbols)))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            rows = list(pool.map(run_one, symbols))
        ok_rows = [r for r in rows if r.get("ok")]
        summary = {
            "markets": len(rows), "completed": len(ok_rows),
            "errors": len(rows) - len(ok_rows),
            "gate_passed": sum(1 for r in ok_rows if r.get("gate_passed")),
            "gate_rejected": sum(1 for r in ok_rows if not r.get("gate_passed")),
        }
        body = {
            "strategy": req.strategy, "venue": req.venue, "interval": req.interval,
            "bars": req.bars, "train_bars": train_bars, "test_bars": test_bars,
            "purge_bars": purge_bars, "took_seconds": round(time.time() - started, 1),
            "results": rows, "summary": summary,
            "note": (
                "Each market runs a full-period backtest and the promotion gate "
                "(walk-forward, sensitivity, doubled costs, PSR, DSR). Past data is not a "
                "forecast. A REJECT verdict means the strategy did not prove an edge."
            ),
        }
        plane.audit(tid).record(
            "markets_scan",
            {"strategy": req.strategy, "venue": req.venue, "interval": req.interval,
             "markets": len(rows), "gate_passed": summary["gate_passed"]},
            tenant_id=tid, actor=ctx.session.username,
        )
        return body

    # -- assistant ---------------------------------------------------------
    @app.post("/api/v1/assistant")
    def assistant_ask(req: AssistantRequest, ctx: RequestContext = Depends(get_ctx)):
        require(ctx, "backtests:run")
        reply = answer_question(req.question, req.context)
        plane.audit(ctx.session.tenant_id).record(
            "assistant_question",
            {"username": ctx.session.username, "mode": reply.get("mode"),
             "chars": len(req.question)},
            tenant_id=ctx.session.tenant_id, actor=ctx.session.username,
        )
        return reply

    @app.get("/api/v1/assistant/status")
    def assistant_status(ctx: RequestContext = Depends(get_ctx)):
        require(ctx, "backtests:run")
        return provider_status()

    @app.post("/api/v1/assistant/test")
    def assistant_test(ctx: RequestContext = Depends(get_ctx)):
        require(ctx, "backtests:run")
        reply = answer_question("What does Sharpe mean?")
        status_info = provider_status()
        plane.audit(ctx.session.tenant_id).record(
            "assistant_test",
            {"mode": reply.get("mode"), "error": reply.get("error", "")[:120]},
            tenant_id=ctx.session.tenant_id, actor=ctx.session.username,
        )
        return {
            "mode": reply.get("mode"), "error": reply.get("error", ""),
            "answer": (reply.get("answer") or "")[:400],
            "configured": status_info["configured"],
            "provider": status_info["provider"], "model": status_info["model"],
            "disclaimer": reply.get("disclaimer", ""),
        }

    return app


def create_app() -> FastAPI:
    """Factory for uvicorn. Requires BREEZY_MASTER_KEY and BREEZY_API_SECRET."""
    master_key = os.environ.get("BREEZY_MASTER_KEY", "")
    api_secret = os.environ.get("BREEZY_API_SECRET", "")
    users: list[UserAccount] = []
    raw_users = os.environ.get("BREEZY_USERS", "")  # format: user:tenant:role:password;...
    for item in raw_users.split(";"):
        item = item.strip()
        if not item:
            continue
        parts = item.split(":", 3)
        if len(parts) != 4:
            raise ValueError("BREEZY_USERS entries must be user:tenant:role:password")
        users.append(UserAccount.create(parts[0], parts[1], parts[2], parts[3]))
    return build_app(
        master_key=master_key, api_secret=api_secret, users=users,
        data_dir=os.environ.get("BREEZY_DATA_DIR", "data"),
        database_url=os.environ.get("BREEZY_DATABASE_URL", "").strip() or None,
    )
