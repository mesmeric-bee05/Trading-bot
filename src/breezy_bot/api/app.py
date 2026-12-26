"""FastAPI control plane.

Security properties enforced here:
- Tenant id and role come only from the signed session token, never from input.
- Every object lookup is scoped by tenant id (object-level authorization).
- Role permissions are checked on every route.
- API keys with withdrawal/transfer rights are rejected at onboarding.
- Secrets are returned masked, never in full, and never logged.
- Login and API requests are rate limited; responses carry basic security headers.
"""

from __future__ import annotations

import math
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Optional

from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field, field_validator

from .. import __version__
from ..config import RiskPolicy
from ..connectors.resilience import TokenBucket
from ..strategy import STRATEGIES, make_strategy
from ..backtest.engine import BacktestConfig, run_backtest
from ..backtest.report import backtest_report_csv
from ..marketdata import check_candle_quality, synthetic_candles
from ..marketdata_live import fetch_ohlcv_candles
from ..observability import Metrics
from .assistant import answer_question

DASHBOARD_HTML = Path(__file__).parent / "static" / "dashboard.html"
from ..security.rbac import ForbiddenError, Role, has_permission
from .auth import AuthService, Session, UserAccount, verify_password
from .service import ControlPlane


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class ConnectionRequest(BaseModel):
    venue: str = Field(min_length=1, max_length=32)
    api_key: str = Field(min_length=4, max_length=256)
    api_secret: str = Field(min_length=4, max_length=256)
    permissions: list[str] = Field(min_length=1, max_length=32)

    @field_validator("venue")
    @classmethod
    def _venue_ok(cls, v: str) -> str:
        if not v.replace("_", "").replace("-", "").isalnum():
            raise ValueError("invalid venue")
        return v.lower()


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


class AssistantRequest(BaseModel):
    question: str = Field(min_length=2, max_length=1000)
    context: dict[str, Any] = Field(default_factory=dict)


@dataclass
class RequestContext:
    session: Session
    client_ip: str


def build_app(
    *,
    master_key: str,
    api_secret: str,
    users: list[UserAccount],
    data_dir: str = "data",
    metrics: Optional[Metrics] = None,
) -> FastAPI:
    plane = ControlPlane(master_key=master_key, data_dir=data_dir)
    auth = AuthService(api_secret)
    app_metrics = metrics or plane.metrics
    by_username = {u.username: u for u in users}
    login_limiter: dict[str, TokenBucket] = {}
    api_limiter: dict[str, TokenBucket] = {}

    app = FastAPI(title="Breezy Trading Bot Control Plane", version=__version__)
    app.state.plane = plane
    app.state.auth = auth
    app.state.metrics = app_metrics
    app.state.users = by_username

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

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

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
        user = by_username.get(req.username)
        if user is None or not verify_password(req.password, user.password_hash):
            app_metrics.inc("auth_failures_total")
            # Uniform error to avoid username enumeration.
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid credentials")
        token = auth.issue(user)
        plane.audit(user.tenant_id).record("login", {"username": user.username},
                                           tenant_id=user.tenant_id, actor=user.username)
        return {"access_token": token, "token_type": "bearer", "expires_in": auth.ttl}

    @app.get("/api/v1/me")
    def me(ctx: RequestContext = Depends(get_ctx)) -> dict[str, str]:
        return {"username": ctx.session.username, "tenant_id": ctx.session.tenant_id,
                "role": ctx.session.role.value}

    # -- connections -------------------------------------------------------
    @app.post("/api/v1/connections", status_code=201)
    def create_connection(req: ConnectionRequest, ctx: RequestContext = Depends(get_ctx)):
        require(ctx, "connections:write")
        try:
            conn = plane.add_connection(
                ctx.session.tenant_id, req.venue, req.api_key, req.api_secret,
                req.permissions, actor=ctx.session.username,
            )
        except ValueError as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
        return conn.public()

    @app.get("/api/v1/connections")
    def list_connections(ctx: RequestContext = Depends(get_ctx)):
        require(ctx, "connections:read")
        return [c.public() for c in plane.list_connections(ctx.session.tenant_id)]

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
        if req.interval not in ("1h", "4h", "1d"):
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "interval must be 1h, 4h, or 1d")
        venue = req.venue
        try:
            stratum = make_strategy(req.strategy, req.params)
            if req.source == "live":
                candles = fetch_ohlcv_candles(
                    req.symbol, req.interval, req.bars, venue=req.venue
                )
                data_quality = check_candle_quality(candles)
                note = (
                    f"Historical simulation on real public candles from {req.venue}. "
                    "A backtest tests a hypothesis on past data. It is not a forecast or evidence of profit."
                )
            else:
                candles = synthetic_candles(symbol=req.symbol, n=req.bars, seed=req.seed)
                data_quality = check_candle_quality(candles)
                note = "Historical simulation on synthetic data. Not a forecast or evidence of profit."
            periods = {"1h": 8760.0, "4h": 2190.0, "1d": 365.0}[req.interval]
            result = run_backtest(stratum, candles,
                                  BacktestConfig(periods_per_year=periods))
        except (ValueError, KeyError) as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 - venue/network failure
            raise HTTPException(
                status.HTTP_502_BAD_GATEWAY,
                f"market data fetch failed: {type(exc).__name__}",
            ) from exc
        curve = result.equity_curve
        step = max(1, len(curve) // 400)
        points = [{"t": ts.isoformat(), "v": float(eq)} for ts, eq in curve[::step]]
        if curve and points[-1]["t"] != curve[-1][0].isoformat():
            points.append({"t": curve[-1][0].isoformat(), "v": float(curve[-1][1])})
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
    )
