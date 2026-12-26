"""Backtest-overfitting statistics: PSR, Deflated Sharpe Ratio, PBO, Monte Carlo.

References:
- Bailey & Lopez de Prado, "The Deflated Sharpe Ratio" (2014).
- Bailey, Borwein, Lopez de Prado, Zhu, "The Probability of Backtest Overfitting" (2016).
These are statistics about a backtest, not proof that a strategy will profit.
"""

from __future__ import annotations

import math
import random
from itertools import combinations
from statistics import fmean, pstdev
from typing import Any, Optional, Sequence

from statistics import NormalDist

EULER_GAMMA = 0.5772156649015329


def _moments(returns: Sequence[float]) -> tuple[float, float, float, float]:
    n = len(returns)
    mean = fmean(returns)
    m2 = sum((r - mean) ** 2 for r in returns) / n
    sd = math.sqrt(m2)
    if sd <= 1e-15:
        return mean, 0.0, 0.0, 3.0
    m3 = sum((r - mean) ** 3 for r in returns) / n
    m4 = sum((r - mean) ** 4 for r in returns) / n
    return mean, sd, m3 / (sd ** 3), m4 / (sd ** 4)


def _sharpe_per_period(returns: Sequence[float]) -> float:
    if len(returns) < 2:
        return 0.0
    sd = pstdev(returns)
    if sd <= 1e-15:
        return 0.0
    return fmean(returns) / sd


def probabilistic_sharpe_ratio(returns: Sequence[float], benchmark_sr: float = 0.0) -> float:
    """PSR: probability that the true per-period Sharpe exceeds benchmark_sr.

    Uses the non-normal correction with skewness and kurtosis (Bailey & Lopez de Prado).
    """
    n = len(returns)
    if n < 3:
        return 0.0
    mean, sd, skew, kurt = _moments(returns)
    if sd <= 1e-15:
        return 0.0
    sr = mean / sd
    denom_sq = 1.0 - skew * sr + (kurt - 1.0) / 4.0 * sr * sr
    if denom_sq <= 1e-15:
        return 0.0
    z = (sr - benchmark_sr) * math.sqrt(n - 1) / math.sqrt(denom_sq)
    return NormalDist().cdf(z)


def expected_max_sharpe(n_trials: int, trial_sr_variance: float) -> float:
    """Expected maximum per-period Sharpe of N independent trials with given variance."""
    if n_trials <= 0 or trial_sr_variance <= 0:
        return 0.0
    if n_trials == 1:
        return 0.0
    nd = NormalDist()
    term1 = (1.0 - EULER_GAMMA) * nd.inv_cdf(1.0 - 1.0 / n_trials)
    term2 = EULER_GAMMA * nd.inv_cdf(1.0 - 1.0 / (n_trials * math.e))
    return math.sqrt(trial_sr_variance) * (term1 + term2)


def deflated_sharpe_ratio(
    returns: Sequence[float],
    trial_sharpes: Optional[Sequence[float]] = None,
    n_trials: Optional[int] = None,
) -> dict[str, float]:
    """Deflated Sharpe Ratio for a backtest that is one of several trials.

    ``trial_sharpes`` are per-period Sharpe values of all trials *including*
    this one. You may pass ``n_trials`` with an estimated variance instead.
    Returns dict with per-period SR, SR0 threshold, DSR (probability) and PSR.
    """
    sr = _sharpe_per_period(returns)
    if trial_sharpes is not None and len(trial_sharpes) > 1:
        variance = pstdev(trial_sharpes) ** 2
        trials = len(trial_sharpes)
    else:
        trials = n_trials if n_trials and n_trials > 1 else 1
        # Conservative fallback: variance of SR across trials approx (SR^2)/2.
        variance = (sr * sr) / 2.0 if sr > 0 else 1e-6
    sr0 = expected_max_sharpe(trials, variance)
    dsr = probabilistic_sharpe_ratio(returns, benchmark_sr=sr0)
    psr = probabilistic_sharpe_ratio(returns, benchmark_sr=0.0)
    return {"sharpe_per_period": sr, "sr0": sr0, "dsr": dsr, "psr": psr, "n_trials": float(trials)}


def probability_of_backtest_overfitting(
    returns_matrix: Sequence[Sequence[float]], n_splits: int = 8
) -> dict[str, Any]:
    """PBO via Combinatorially Symmetric Cross-Validation (CSCV).

    ``returns_matrix``: N strategies, each a return series of equal length T.
    The series are split into S contiguous blocks; for each choice of S/2
    in-sample blocks, the best in-sample strategy is found and its rank is
    measured out-of-sample. PBO is the fraction of splits where the chosen
    strategy lands below the out-of-sample median. High PBO = selection is
    fitting noise. Requires N >= 2 and T >= S.
    """
    n = len(returns_matrix)
    if n < 2:
        return {"pbo": None, "n_combos": 0, "message": "need at least 2 strategies"}
    t = min(len(r) for r in returns_matrix)
    if n_splits < 4 or n_splits % 2 != 0:
        n_splits = max(4, n_splits - (n_splits % 2))
    if t < n_splits:
        return {"pbo": None, "n_combos": 0, "message": "series too short for CSCV"}
    block = t // n_splits
    usable = block * n_splits
    series = [list(r[:usable]) for r in returns_matrix]
    blocks = [[s[b * block:(b + 1) * block] for b in range(n_splits)] for s in series]
    combos = list(combinations(range(n_splits), n_splits // 2))
    # Deterministic cap on combinations for speed.
    if len(combos) > 140:
        step = len(combos) / 140.0
        combos = [combos[int(i * step)] for i in range(140)]

    overfit = 0
    logits: list[float] = []
    for is_blocks in combos:
        is_set = set(is_blocks)
        oos_blocks = tuple(b for b in range(n_splits) if b not in is_set)
        is_sharpes = []
        oos_sharpes = []
        for s_idx in range(n):
            is_ret = [x for b in is_blocks for x in blocks[s_idx][b]]
            oos_ret = [x for b in oos_blocks for x in blocks[s_idx][b]]
            is_sharpes.append(_sharpe_per_period(is_ret))
            oos_sharpes.append(_sharpe_per_period(oos_ret))
        best = max(range(n), key=lambda i: is_sharpes[i])
        chosen_oos = oos_sharpes[best]
        rank = 1 + sum(1 for v in oos_sharpes if v < chosen_oos)
        omega = rank / (n + 1.0)
        logit = math.log(omega / (1.0 - omega))
        logits.append(logit)
        if logit <= 0:
            overfit += 1
    return {
        "pbo": overfit / len(combos),
        "n_combos": len(combos),
        "n_strategies": n,
        "median_logit": sorted(logits)[len(logits) // 2],
    }


def bootstrap_trade_pnls(
    trade_pnls: Sequence[float], n_sims: int = 1000, seed: int = 12345
) -> dict[str, float]:
    """Bootstrap the total P&L of the trade sequence (resample with replacement)."""
    if not trade_pnls:
        return {"median": 0.0, "p05": 0.0, "p95": 0.0, "prob_loss": 0.0}
    rng = random.Random(seed)
    n = len(trade_pnls)
    totals = sorted(
        sum(trade_pnls[rng.randrange(n)] for _ in range(n)) for _ in range(n_sims)
    )
    return {
        "median": totals[n_sims // 2],
        "p05": totals[int(0.05 * n_sims)],
        "p95": totals[min(n_sims - 1, int(0.95 * n_sims))],
        "prob_loss": sum(1 for t in totals if t < 0) / n_sims,
    }
