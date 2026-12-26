"""Portfolio construction: volatility-based risk parity, caps, capacity penalty, correlation."""

from __future__ import annotations

import math
from typing import Mapping, Sequence


def _cap_and_normalize(raw: Mapping[str, float], max_weight: float, min_weight: float) -> dict[str, float]:
    positive = {k: max(v, 0.0) for k, v in raw.items() if v > 0}
    if not positive:
        return {k: 0.0 for k in raw}
    total = sum(positive.values())
    weights = {k: v / total for k, v in positive.items()}
    # Iterative capping so capped strategies redistribute to the rest.
    for _ in range(20):
        capped = {k: min(w, max_weight) for k, w in weights.items()}
        remaining = 1.0 - sum(capped.values())
        if remaining <= 1e-12:
            break
        free = [k for k, w in weights.items() if w < max_weight - 1e-12]
        if not free:
            break
        free_sum = sum(weights[k] for k in free)
        if free_sum <= 0:
            break
        for k in free:
            weights[k] += remaining * weights[k] / free_sum
    weights = {k: min(w, max_weight) for k, w in weights.items()}
    total = sum(weights.values())
    if total > 0:
        weights = {k: w / total for k, w in weights.items()}
    weights = {k: (w if w >= min_weight else 0.0) for k, w in weights.items()}
    total = sum(weights.values())
    if total > 0:
        weights = {k: w / total for k, w in weights.items()}
    return weights


def inverse_vol_weights(
    vols: Mapping[str, float],
    max_weight: float = 0.30,
    min_weight: float = 0.02,
    capacity_penalty: Mapping[str, float] | None = None,
) -> dict[str, float]:
    """Risk-parity-style allocation: weight proportional to 1/volatility.

    ``capacity_penalty`` maps strategy id to utilization in [0, 1]; weights are
    scaled by 1/(1+utilization) so strategies near capacity get less capital.
    """
    raw: dict[str, float] = {}
    for k, vol in vols.items():
        if vol <= 0 or not math.isfinite(vol):
            continue
        util = 0.0
        if capacity_penalty and k in capacity_penalty:
            util = max(0.0, min(1.0, capacity_penalty[k]))
        raw[k] = (1.0 / vol) / (1.0 + util)
    for k in vols:
        raw.setdefault(k, 0.0)
    return _cap_and_normalize(raw, max_weight, min_weight)


def risk_parity_weights(
    returns: Mapping[str, Sequence[float]],
    max_weight: float = 0.30,
    min_weight: float = 0.02,
) -> dict[str, float]:
    """Long-only iterative risk parity using the full covariance matrix.

    Falls back to inverse-volatility when series are too short or degenerate.
    """
    keys = [k for k in returns if len(returns[k]) >= 2]
    n = len(keys)
    if n == 0:
        return {k: 0.0 for k in returns}
    m = min(len(returns[k]) for k in keys)
    if m < 2:
        return inverse_vol_weights({}, max_weight, min_weight)
    series = {k: [float(x) for x in returns[k][-m:]] for k in keys}
    means = {k: sum(v) / m for k, v in series.items()}
    cov = [[0.0] * n for _ in range(n)]
    for i, ki in enumerate(keys):
        for j, kj in enumerate(keys):
            s = sum((series[ki][t] - means[ki]) * (series[kj][t] - means[kj]) for t in range(m))
            cov[i][j] = s / (m - 1)
    # Start from inverse-volatility weights and iterate risk contributions.
    vols = {k: math.sqrt(max(cov[i][i], 1e-18)) for i, k in enumerate(keys)}
    w = inverse_vol_weights(vols, max_weight=max_weight, min_weight=min_weight)
    x = [w.get(k, 0.0) for k in keys]
    for _ in range(100):
        port_var = sum(x[i] * cov[i][j] * x[j] for i in range(n) for j in range(n))
        if port_var <= 1e-18:
            break
        marginal = [sum(cov[i][j] * x[j] for j in range(n)) for i in range(n)]
        target = port_var / n
        for i in range(n):
            rc = x[i] * marginal[i]
            if rc > 1e-18:
                x[i] *= (target / rc) ** 0.25
        total = sum(x)
        if total > 0:
            x = [v / total for v in x]
    raw = {k: x[i] for i, k in enumerate(keys)}
    for k in returns:
        raw.setdefault(k, 0.0)
    return _cap_and_normalize(raw, max_weight, min_weight)


def correlation_matrix(returns: Mapping[str, Sequence[float]]) -> dict[str, dict[str, float]]:
    keys = list(returns)
    n = len(keys)
    out: dict[str, dict[str, float]] = {k: {} for k in keys}
    for i in range(n):
        for j in range(n):
            a, b = returns[keys[i]], returns[keys[j]]
            m = min(len(a), len(b))
            if m < 2:
                out[keys[i]][keys[j]] = 0.0
                continue
            ma, mb = sum(a[-m:]) / m, sum(b[-m:]) / m
            cov = sum((a[len(a) - m + t] - ma) * (b[len(b) - m + t] - mb) for t in range(m))
            va = sum((a[len(a) - m + t] - ma) ** 2 for t in range(m))
            vb = sum((b[len(b) - m + t] - mb) ** 2 for t in range(m))
            denom = math.sqrt(va * vb)
            out[keys[i]][keys[j]] = cov / denom if denom > 0 else 0.0
    return out
