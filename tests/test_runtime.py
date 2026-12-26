"""Paper trading runtime: shared risk/OMS path, reconciliation, audit, kill switch."""

from decimal import Decimal

from breezy_bot.config import RiskPolicy
from breezy_bot.marketdata import synthetic_candles
from breezy_bot.risk import KillSwitch
from breezy_bot.runtime import PaperTradingEngine
from breezy_bot.security.audit import AuditLog
from breezy_bot.strategy import make_strategy


def test_paper_engine_runs_full_path(policy, tmp_path):
    audit = AuditLog(tmp_path / "audit.jsonl")
    engine = PaperTradingEngine(
        make_strategy("vol_trend"), policy, Decimal("10000"), audit=audit,
    )
    candles = synthetic_candles(n=600, seed=42)
    result = engine.run(candles)
    assert len(result.fills) > 0
    assert result.reconciliation is not None and result.reconciliation.ok
    assert engine.account.equity() == engine.account.equity_curve[-1][1]
    ok, bad = audit.verify()
    assert ok, bad
    assert audit.length > 0


def test_kill_switch_blocks_paper_trading(policy, tmp_path):
    ks = KillSwitch(tmp_path / "ks.json")
    ks.trigger("admin", "halt test")
    engine = PaperTradingEngine(make_strategy("vol_trend"), policy, Decimal("10000"),
                                kill_switch=ks)
    result = engine.run(synthetic_candles(n=700, seed=42), reconcile_at_end=False)
    assert result.fills == []
    assert result.rejected and all(r["reason"] == "KILL_SWITCH_ACTIVE" for r in result.rejected)


def test_policy_rejections_are_recorded(policy, tmp_path):
    policy.max_order_notional = Decimal("100")
    engine = PaperTradingEngine(make_strategy("vol_trend"), policy, Decimal("10000"))
    result = engine.run(synthetic_candles(n=700, seed=42))
    assert result.fills == []
    assert result.rejected
    assert engine.account.positions == {}


def test_stale_data_blocks_orders(policy):
    policy.max_data_age_seconds = Decimal("-1")  # impossible freshness requirement
    engine = PaperTradingEngine(make_strategy("mean_reversion"), policy, Decimal("10000"))
    result = engine.run(synthetic_candles(n=400, seed=1))
    assert result.fills == []
    assert all(r["reason"] == "STALE_DATA" for r in result.rejected)
