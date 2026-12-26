"""Typed configuration. Fail fast at startup on invalid values."""

from __future__ import annotations

import os
from decimal import Decimal
from pathlib import Path
from typing import Literal, Optional

import yaml
from pydantic import BaseModel, Field, field_validator


class RiskPolicy(BaseModel):
    """Hard limits enforced by the risk engine. All values have safe defaults."""

    # Order level
    max_order_notional: Decimal = Decimal("20000")
    min_order_notional: Decimal = Decimal("10")
    price_collar_pct: Decimal = Decimal("1.0")
    max_orders_per_minute: int = 10
    max_open_orders: int = 10

    # Position / exposure
    max_position_notional_per_symbol: Decimal = Decimal("10000")
    max_gross_exposure: Decimal = Decimal("25000")
    max_position_pct_equity: Decimal = Decimal("50.0")
    leverage_limit: Decimal = Decimal("1.0")

    # Loss / drawdown
    max_daily_loss_pct: Decimal = Decimal("2.0")
    max_drawdown_pct: Decimal = Decimal("10.0")
    risk_per_trade_pct: Decimal = Decimal("0.5")

    # Data and venue
    max_data_age_seconds: Decimal = Decimal("5.0")
    require_fresh_data: bool = True

    # Lists
    allowed_symbols: list[str] = Field(default_factory=lambda: ["BTC/USDT", "ETH/USDT"])
    blocked_symbols: list[str] = Field(default_factory=list)
    allowed_venues: list[str] = Field(default_factory=lambda: ["paper", "binance", "bybit", "okx"])

    # Behaviour
    shadow_mode: bool = False
    allow_fractional: bool = True

    @field_validator(
        "max_order_notional", "min_order_notional", "max_position_notional_per_symbol",
        "max_gross_exposure",
    )
    @classmethod
    def _positive_money(cls, v: Decimal) -> Decimal:
        if v <= 0:
            raise ValueError("must be positive")
        return v

    @field_validator("price_collar_pct", "max_position_pct_equity", "max_drawdown_pct")
    @classmethod
    def _valid_pct(cls, v: Decimal) -> Decimal:
        if v <= 0 or v > 100:
            raise ValueError("must be in (0, 100]")
        return v

    @field_validator("max_daily_loss_pct")
    @classmethod
    def _valid_loss_pct(cls, v: Decimal) -> Decimal:
        if v <= 0 or v > 100:
            raise ValueError("must be in (0, 100]")
        return v

    @field_validator("max_orders_per_minute", "max_open_orders")
    @classmethod
    def _positive_int(cls, v: int) -> int:
        if v <= 0:
            raise ValueError("must be positive")
        return v


class RiskPolicyFile(BaseModel):
    risk: RiskPolicy = Field(default_factory=RiskPolicy)


def load_risk_policy(path: Optional[str | Path] = None) -> RiskPolicy:
    if path is None:
        path = os.environ.get("BREEZY_RISK_POLICY", "configs/risk_policy.yaml")
    p = Path(path)
    if not p.exists():
        # Safe defaults still apply when the file is absent.
        return RiskPolicy()
    raw = yaml.safe_load(p.read_text()) or {}
    return RiskPolicyFile(**raw).risk


class ExchangeLimits(BaseModel):
    """Per-venue instrument limits used to normalise orders."""

    price_step: Decimal = Decimal("0.01")
    qty_step: Decimal = Decimal("0.00001")
    min_qty: Decimal = Decimal("0.00001")
    min_notional: Decimal = Decimal("10")


class VenueConfig(BaseModel):
    venue: str
    maker_fee_bps: Decimal = Decimal("10")
    taker_fee_bps: Decimal = Decimal("10")
    half_spread_bps: Decimal = Decimal("5")
    latency_ms: int = 50
    limits: dict[str, ExchangeLimits] = Field(default_factory=dict)


class EngineConfig(BaseModel):
    mode: Literal["paper", "live"] = "paper"
    allow_live: bool = False
    live_confirmation: Optional[str] = None
    require_reconciliation_on_start: bool = True


class Settings(BaseModel):
    """Application settings loaded from the environment. Secrets stay in env."""

    master_key: str = ""
    risk_policy_path: str = "configs/risk_policy.yaml"
    data_dir: str = "data"
    audit_dir: str = "data/audit"
    engine: EngineConfig = Field(default_factory=EngineConfig)
    venues: list[VenueConfig] = Field(default_factory=list)

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            master_key=os.environ.get("BREEZY_MASTER_KEY", ""),
            risk_policy_path=os.environ.get("BREEZY_RISK_POLICY", "configs/risk_policy.yaml"),
            data_dir=os.environ.get("BREEZY_DATA_DIR", "data"),
            audit_dir=os.environ.get("BREEZY_AUDIT_DIR", "data/audit"),
        )
