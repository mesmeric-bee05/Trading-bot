"""Market data: canonical candles, quality checks, loaders, synthetic data, indicators."""

from __future__ import annotations

import csv
import math
import random
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from statistics import fmean, pstdev
from typing import Iterable, Optional

from .core import Candle, Quote, ZERO, dec, ensure_utc, sha256_hex


# --------------------------------------------------------------------------
# Loaders
# --------------------------------------------------------------------------
def load_candles_csv(path: str | Path, symbol: str | None = None) -> list[Candle]:
    """Load OHLCV CSV: ts,symbol,open,high,low,close,volume (symbol optional)."""
    candles: list[Candle] = []
    with Path(path).open("r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            ts = row["ts"].replace("Z", "+00:00")
            candles.append(
                Candle(
                    symbol=row.get("symbol") or symbol or "UNKNOWN",
                    ts=ensure_utc(datetime.fromisoformat(ts)),
                    open=dec(row["open"]), high=dec(row["high"]),
                    low=dec(row["low"]), close=dec(row["close"]),
                    volume=dec(row["volume"]),
                )
            )
    return candles


def candles_to_csv(candles: Iterable[Candle], path: str | Path) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["ts", "symbol", "open", "high", "low", "close", "volume"])
        for c in candles:
            w.writerow([c.ts.isoformat(), c.symbol, c.open, c.high, c.low, c.close, c.volume])


def data_fingerprint(candles: list[Candle]) -> str:
    """Stable hash of a data snapshot so backtests can be reproduced exactly."""
    rows = "|".join(
        f"{c.ts.isoformat()},{c.open},{c.high},{c.low},{c.close},{c.volume}" for c in candles
    )
    return sha256_hex(rows)


# --------------------------------------------------------------------------
# Synthetic data (deterministic, clearly labelled as simulated)
# --------------------------------------------------------------------------
def synthetic_candles(
    symbol: str = "BTC/USDT",
    n: int = 1500,
    interval: timedelta = timedelta(hours=1),
    start: datetime = datetime(2025, 1, 1, tzinfo=timezone.utc),
    start_price: float = 50_000.0,
    annual_drift: float = 0.08,
    annual_vol: float = 0.45,
    seed: int = 42,
) -> list[Candle]:
    """Generate a GBM price path with a slow regime cycle, plus volume.

    This is simulated data for tests and demos only. It is not market data.
    """
    rng = random.Random(seed)
    periods_per_year = 365 * 24 * 3600 / interval.total_seconds()
    dt = 1.0 / periods_per_year
    mu = annual_drift
    sigma = annual_vol
    out: list[Candle] = []
    price = start_price
    for i in range(n):
        # Slow, deterministic regime cycle so trend and mean-reversion strategies
        # both see something to do.
        cycle = 0.35 * math.sin(2 * math.pi * i / 420.0)
        drift = (mu + cycle) * dt
        shock = rng.gauss(0.0, 1.0)
        ret = drift + sigma * math.sqrt(dt) * shock
        close = max(1e-6, price * math.exp(ret))
        open_ = price
        wick = abs(rng.gauss(0.0, 0.4)) * sigma * math.sqrt(dt) * price
        high = max(open_, close) + wick
        low = max(1e-6, min(open_, close) - wick)
        volume = abs(rng.gauss(1000.0, 250.0)) * (1.0 + 2.0 * abs(ret) / (sigma * math.sqrt(dt)))
        out.append(
            Candle(
                symbol=symbol,
                ts=start + interval * i,
                open=dec(round(open_, 2)), high=dec(round(high, 2)),
                low=dec(round(low, 2)), close=dec(round(close, 2)),
                volume=dec(round(volume, 2)),
            )
        )
        price = close
    return out


def synthetic_quotes(candles: list[Candle], half_spread_bps: float = 4.0) -> list[Quote]:
    """Quotes derived from candle closes, for order-book style simulation."""
    hs = Decimal(str(half_spread_bps)) / Decimal(10_000)
    quotes = []
    for c in candles:
        mid = c.close
        bid = (mid * (1 - hs)).quantize(Decimal("0.01"))
        ask = (mid * (1 + hs)).quantize(Decimal("0.01"))
        quotes.append(Quote(symbol=c.symbol, ts=c.ts, bid=bid, ask=ask,
                            bid_size=Decimal("5"), ask_size=Decimal("5")))
    return quotes


# --------------------------------------------------------------------------
# Data quality checks (anti silent-corruption)
# --------------------------------------------------------------------------
@dataclass
class QualityReport:
    symbol: str
    count: int
    duplicates: int = 0
    out_of_order: int = 0
    gaps: int = 0
    zero_volume: int = 0
    outliers: int = 0
    issues: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.issues


def check_candle_quality(
    candles: list[Candle],
    expected_interval: Optional[timedelta] = None,
    max_gap_multiplier: float = 2.5,
    outlier_z: float = 12.0,
) -> QualityReport:
    """Detect duplicates, ordering errors, time gaps, zero volume, and outliers."""
    symbol = candles[0].symbol if candles else "UNKNOWN"
    rep = QualityReport(symbol=symbol, count=len(candles))
    if not candles:
        rep.issues.append("empty series")
        return rep
    if expected_interval is None and len(candles) > 1:
        deltas = sorted((candles[i + 1].ts - candles[i].ts) for i in range(len(candles) - 1))
        expected_interval = deltas[len(deltas) // 2]
    prev_ts: Optional[datetime] = None
    closes: list[float] = []
    for i, c in enumerate(candles):
        if prev_ts is not None:
            delta = c.ts - prev_ts
            if delta == timedelta(0):
                rep.duplicates += 1
                rep.issues.append(f"duplicate timestamp at index {i}")
            elif delta < timedelta(0):
                rep.out_of_order += 1
                rep.issues.append(f"out-of-order timestamp at index {i}")
            elif expected_interval and delta > expected_interval * max_gap_multiplier:
                rep.gaps += 1
                rep.issues.append(f"gap of {delta} before index {i}")
        if c.volume == ZERO:
            rep.zero_volume += 1
        closes.append(float(c.close))
        prev_ts = c.ts
    if len(closes) > 30:
        mean = fmean(closes)
        sd = pstdev(closes)
        if sd > 0:
            for i, v in enumerate(closes):
                if abs(v - mean) / sd > outlier_z:
                    rep.outliers += 1
                    rep.issues.append(f"price outlier at index {i}")
    return rep


# --------------------------------------------------------------------------
# Indicators (all causal: value at i uses only data <= i)
# --------------------------------------------------------------------------
def sma(values: list[float], n: int) -> list[Optional[float]]:
    out: list[Optional[float]] = [None] * len(values)
    if n <= 0:
        raise ValueError("n must be positive")
    running = 0.0
    for i, v in enumerate(values):
        running += v
        if i >= n:
            running -= values[i - n]
        if i >= n - 1:
            out[i] = running / n
    return out


def ema(values: list[float], n: int) -> list[Optional[float]]:
    out: list[Optional[float]] = [None] * len(values)
    if n <= 0:
        raise ValueError("n must be positive")
    alpha = 2.0 / (n + 1.0)
    prev: Optional[float] = None
    for i, v in enumerate(values):
        if i == n - 1:
            prev = fmean(values[:n])
            out[i] = prev
        elif i >= n and prev is not None:
            prev = alpha * v + (1 - alpha) * prev
            out[i] = prev
    return out


def rolling_std(values: list[float], n: int) -> list[Optional[float]]:
    out: list[Optional[float]] = [None] * len(values)
    if n <= 1:
        raise ValueError("n must be > 1")
    for i in range(n - 1, len(values)):
        out[i] = pstdev(values[i - n + 1 : i + 1])
    return out


def atr(candles: list[Candle], n: int = 14) -> list[Optional[float]]:
    """Average true range, Wilder smoothing."""
    out: list[Optional[float]] = [None] * len(candles)
    if len(candles) <= n:
        return out
    trs: list[float] = []
    for i, c in enumerate(candles):
        if i == 0:
            trs.append(float(c.high - c.low))
        else:
            pc = candles[i - 1].close
            trs.append(float(max(c.high - c.low, abs(c.high - pc), abs(c.low - pc))))
    first = fmean(trs[1 : n + 1])
    out[n] = first
    prev = first
    for i in range(n + 1, len(candles)):
        prev = (prev * (n - 1) + trs[i]) / n
        out[i] = prev
    return out


def log_returns(closes: Iterable[Decimal | float]) -> list[float]:
    vals = [float(c) for c in closes]
    return [math.log(vals[i] / vals[i - 1]) for i in range(1, len(vals)) if vals[i - 1] > 0 and vals[i] > 0]
