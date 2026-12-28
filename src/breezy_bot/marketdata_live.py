"""Real market data from public exchange endpoints (ccxt, no API keys).

Public OHLCV candles are read-only market data. They never touch account keys.
The loader is explicit about the venue and the time range so results can be
reproduced. For a permanent record, save the candles to CSV and pass the file
to the backtest instead of fetching again.

Install the optional dependency with:  pip install -e ".[live]"
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional, Sequence

from .core import Candle, dec

TIMEFRAMES: dict[str, timedelta] = {
    "1m": timedelta(minutes=1),
    "5m": timedelta(minutes=5),
    "15m": timedelta(minutes=15),
    "1h": timedelta(hours=1),
    "4h": timedelta(hours=4),
    "1d": timedelta(days=1),
}

# Venues with free public OHLCV access. Order matters: the first venue that
# serves the symbol and is reachable from your network is used.
DEFAULT_VENUES: tuple[str, ...] = ("okx", "kraken", "coinbase", "binance")


def _require_ccxt():
    try:
        import ccxt  # type: ignore[import-not-found]
    except ImportError as exc:  # pragma: no cover - optional dependency
        raise RuntimeError(
            "ccxt is not installed; install the 'live' extra: pip install -e '.[live]'"
        ) from exc
    return ccxt


def fetch_ohlcv_candles(
    symbol: str = "BTC/USDT",
    timeframe: str = "1h",
    bars: int = 1000,
    *,
    venue: str = "okx",
    since: Optional[datetime] = None,
    max_calls: int = 40,
) -> list[Candle]:
    """Fetch up to ``bars`` of the most recent OHLCV candles from one venue.

    Raises RuntimeError if ccxt is missing, ValueError for unknown venue,
    timeframe or symbol, and RuntimeError if the venue returns no data.
    """
    ccxt = _require_ccxt()
    if timeframe not in TIMEFRAMES:
        raise ValueError(f"unsupported timeframe: {timeframe}")
    if bars < 1:
        raise ValueError("bars must be >= 1")
    if venue not in ccxt.exchanges:
        raise ValueError(f"unknown venue: {venue}")
    if not getattr(ccxt, venue).has.get("fetchOHLCV", True):
        raise ValueError(f"venue {venue} does not support OHLCV data")

    ex = getattr(ccxt, venue)({"enableRateLimit": True, "options": {"defaultType": "spot"}})
    ex.load_markets()
    if symbol not in ex.markets:
        raise ValueError(f"symbol {symbol} is not listed on {venue}")

    tf_ms = int(ex.parse_timeframe(timeframe) * 1000)
    if since is not None:
        cursor = int(since.timestamp() * 1000)
    else:
        cursor = ex.milliseconds() - bars * tf_ms

    rows: dict[int, list] = {}
    calls = 0
    while len(rows) < bars and calls < max_calls:
        calls += 1
        remaining = bars - len(rows)
        batch = ex.fetch_ohlcv(symbol, timeframe, since=cursor, limit=min(1000, remaining))
        if not batch:
            break
        for r in batch:
            rows[int(r[0])] = r
        last_ts = int(batch[-1][0])
        next_cursor = last_ts + tf_ms
        if next_cursor <= cursor:
            break
        cursor = next_cursor
        if len(rows) >= bars:
            break

    if not rows:
        raise RuntimeError(f"venue {venue} returned no candles for {symbol} {timeframe}")

    ordered = [rows[k] for k in sorted(rows)][-bars:]
    return [
        Candle(
            symbol=symbol,
            ts=datetime.fromtimestamp(int(r[0]) / 1000, tz=timezone.utc),
            open=dec(str(r[1])), high=dec(str(r[2])),
            low=dec(str(r[3])), close=dec(str(r[4])),
            volume=dec(str(r[5] or 0)),
        )
        for r in ordered
    ]


def fetch_from_any_venue(
    symbol: str = "BTC/USDT",
    timeframe: str = "1h",
    bars: int = 1000,
    *,
    venues: Sequence[str] = DEFAULT_VENUES,
) -> tuple[str, list[Candle]]:
    """Try venues in order. Returns (venue, candles) for the first that works."""
    errors: list[str] = []
    for venue in venues:
        try:
            return venue, fetch_ohlcv_candles(symbol, timeframe, bars, venue=venue)
        except Exception as exc:  # noqa: BLE001 - try the next public venue
            errors.append(f"{venue}: {type(exc).__name__}: {str(exc)[:120]}")
    raise RuntimeError("no venue returned data (" + "; ".join(errors) + ")")


def fetch_order_book(
    symbol: str = "BTC/USDT",
    *,
    venue: str = "okx",
    limit: int = 20,
) -> dict:
    """Read the public spot order book for one market (no API keys needed).

    Returns bids and asks as [[price, size], ...], best price first. Raises
    ValueError for bad input and RuntimeError if the venue returns no book.
    """
    ccxt = _require_ccxt()
    if venue not in ccxt.exchanges:
        raise ValueError(f"unknown venue: {venue}")
    limit = max(5, min(int(limit), 50))
    ex = getattr(ccxt, venue)({"enableRateLimit": True, "options": {"defaultType": "spot"}})
    ex.load_markets()
    if symbol not in ex.markets:
        raise ValueError(f"symbol {symbol} is not listed on {venue}")
    book = ex.fetch_order_book(symbol, limit=limit)
    bids = [[float(p), float(q)] for p, q, *_ in (book.get("bids") or [])][:limit]
    asks = [[float(p), float(q)] for p, q, *_ in (book.get("asks") or [])][:limit]
    if not bids or not asks:
        raise RuntimeError("venue returned an empty order book")
    return {
        "venue": venue,
        "symbol": symbol,
        "timestamp": book.get("timestamp"),
        "bids": bids,
        "asks": asks,
    }
