"""Performance and risk metrics from an equity curve and fills.

All metrics are descriptive statistics of a historical simulation, not
predictions. They are computed from per-bar equity and trade P&L.
"""

from __future__ import annotations

import math
from datetime import datetime
from decimal import Decimal
from statistics import fmean, pstdev
from typing import Any, Optional, Sequence

from ..core import Fill, ZERO


def returns_from_equity(equity: Sequence[float]) -> list[float]:
    out: list[float] = []
    for i in range(1, len(equity)):
        prev = equity[i - 1]
        if prev <= 0:
            out.append(0.0)
        else:
            out.append(equity[i] / prev - 1.0)
    return out


def max_drawdown(equity: Sequence[float]) -> tuple[float, int]:
    """Return (max drawdown fraction in [0,1], longest drawdown duration in bars)."""
    peak = -math.inf
    max_dd = 0.0
    peak_idx = 0
    max_dur = 0
    cur_peak_idx = 0
    for i, value in enumerate(equity):
        if value > peak:
            peak = value
            cur_peak_idx = i
        if peak > 0:
            dd = (peak - value) / peak
            if dd > max_dd:
                max_dd = dd
            if dd > 1e-12:
                max_dur = max(max_dur, i - cur_peak_idx)
    _ = (peak_idx, peak_idx)
    return max_dd, max_dur


def sharpe_ratio(returns: Sequence[float], periods_per_year: float,
                 rf_per_period: float = 0.0) -> float:
    if len(returns) < 2:
        return 0.0
    excess = [r - rf_per_period for r in returns]
    sd = pstdev(excess)
    if sd <= 1e-15:
        return 0.0
    return fmean(excess) / sd * math.sqrt(periods_per_year)


def sortino_ratio(returns: Sequence[float], periods_per_year: float,
                  target: float = 0.0) -> float:
    if len(returns) < 2:
        return 0.0
    downside = [min(0.0, r - target) ** 2 for r in returns]
    dd = math.sqrt(sum(downside) / len(returns))
    if dd <= 1e-15:
        return 0.0
    return (fmean(returns) - target) / dd * math.sqrt(periods_per_year)


def _safe_ann_return(total_return: float, n_periods: int, periods_per_year: float) -> float:
    if n_periods <= 0:
        return 0.0
    growth = 1.0 + total_return
    if growth <= 0:
        return -1.0
    exponent = periods_per_year / n_periods
    # Clamp extreme extrapolation for very short samples.
    exponent = min(exponent, 50.0)
    return growth ** exponent - 1.0


def series_metrics(
    returns: Sequence[float],
    periods_per_year: float,
    trade_pnls: Optional[Sequence[float]] = None,
    fees: float = 0.0,
    turnover: Optional[float] = None,
) -> dict[str, Any]:
    """Metrics from a per-period return series."""
    n = len(returns)
    equity = [1.0]
    for r in returns:
        equity.append(equity[-1] * max(1e-12, 1.0 + r))
    total_return = equity[-1] - 1.0
    ann_ret = _safe_ann_return(total_return, n, periods_per_year)
    ann_vol = pstdev(returns) * math.sqrt(periods_per_year) if n > 1 else 0.0
    sharpe = sharpe_ratio(returns, periods_per_year)
    sortino = sortino_ratio(returns, periods_per_year)
    mdd, mdd_dur = max_drawdown(equity)
    calmar = ann_ret / mdd if mdd > 1e-12 else 0.0

    # Historical tail risk from period returns.
    var99 = 0.0
    cvar99 = 0.0
    if n >= 2:
        s = sorted(returns)
        idx = max(0, int(0.01 * n) - 1) if int(0.01 * n) >= 1 else 0
        var99 = max(0.0, -s[idx])
        tail = [r for r in s if r <= s[idx]]
        cvar99 = max(0.0, -fmean(tail)) if tail else var99

    out: dict[str, Any] = {
        "periods": n,
        "total_return": total_return,
        "annualized_return": ann_ret,
        "annualized_vol": ann_vol,
        "sharpe": sharpe,
        "sortino": sortino,
        "calmar": calmar,
        "max_drawdown": mdd,
        "max_drawdown_duration": mdd_dur,
        "var_99": var99,
        "cvar_99": cvar99,
    }
    if trade_pnls is not None:
        wins = [p for p in trade_pnls if p > 0]
        losses = [p for p in trade_pnls if p < 0]
        gross_win = sum(wins)
        gross_loss = -sum(losses)
        out.update({
            "total_trades": len(trade_pnls),
            "win_rate": (len(wins) / len(trade_pnls)) if trade_pnls else 0.0,
            "profit_factor": (gross_win / gross_loss) if gross_loss > 1e-12 else (
                float("inf") if gross_win > 0 else 0.0),
            "avg_trade_pnl": fmean(trade_pnls) if trade_pnls else 0.0,
        })
    if turnover is not None:
        out["turnover"] = turnover
    out["fees"] = fees
    return out


def compute_metrics(
    equity_curve: Sequence[tuple[datetime, Decimal]],
    fills: Sequence[Fill],
    trade_pnls: Sequence[Decimal],
    periods_per_year: float,
    starting_cash: Decimal,
) -> dict[str, Any]:
    equity = [float(e) for _, e in equity_curve]
    returns = returns_from_equity(equity)
    fees = float(sum((f.fee for f in fills), ZERO))
    notional = sum((f.qty * f.price for f in fills), ZERO)
    avg_equity = fmean(equity) if equity else float(starting_cash)
    turnover = float(notional) / avg_equity if avg_equity > 0 else 0.0
    m = series_metrics(
        returns, periods_per_year, trade_pnls=[float(p) for p in trade_pnls],
        fees=fees, turnover=turnover,
    )
    m["ending_equity"] = equity[-1] if equity else float(starting_cash)
    m["total_fees"] = fees
    m["total_notional_traded"] = float(notional)
    m["total_fills"] = len(fills)
    return m
