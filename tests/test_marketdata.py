"""Market data quality checks, deterministic synthetic data, and causal indicators."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from breezy_bot.core import Candle
from breezy_bot.marketdata import (
    atr, candles_to_csv, check_candle_quality, data_fingerprint, ema, load_candles_csv,
    log_returns, rolling_std, sma, synthetic_candles, synthetic_quotes,
)


def _c(ts, price="100"):
    return Candle("BTC/USDT", ts, Decimal(price), Decimal(price), Decimal(price),
                  Decimal(price), Decimal("10"))


def test_synthetic_is_deterministic():
    a = synthetic_candles(n=50, seed=1)
    b = synthetic_candles(n=50, seed=1)
    c = synthetic_candles(n=50, seed=2)
    assert a == b
    assert a != c
    assert len(a) == 50


def test_quality_ok_on_clean_series():
    candles = synthetic_candles(n=100, seed=3)
    rep = check_candle_quality(candles)
    assert rep.ok and rep.count == 100 and rep.gaps == 0 and rep.duplicates == 0


def test_quality_detects_duplicate_out_of_order_and_gap():
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    candles = [
        _c(t0), _c(t0),                                  # duplicate
        _c(t0 + timedelta(hours=1)),
        _c(t0 - timedelta(hours=1)),                     # out of order
        _c(t0 + timedelta(hours=10)),                    # gap
    ]
    rep = check_candle_quality(candles, expected_interval=timedelta(hours=1))
    assert rep.duplicates == 1
    assert rep.out_of_order == 1
    assert rep.gaps >= 1
    assert not rep.ok


def test_quality_empty():
    rep = check_candle_quality([])
    assert not rep.ok


def test_csv_roundtrip_and_fingerprint(tmp_path):
    candles = synthetic_candles(n=20, seed=5)
    p = tmp_path / "data.csv"
    candles_to_csv(candles, p)
    loaded = load_candles_csv(p)
    assert loaded == candles
    assert data_fingerprint(loaded) == data_fingerprint(candles)


def test_sma_is_causal_and_correct():
    out = sma([1, 2, 3, 4, 5], 3)
    assert out[:2] == [None, None]
    assert out[2:] == [2.0, 3.0, 4.0]


def test_ema_and_rolling_std():
    vals = [float(i) for i in range(1, 21)]
    e = ema(vals, 5)
    assert e[3] is None and e[4] == 3.0
    assert e[19] is not None and e[19] > e[4]
    s = rolling_std(vals, 5)
    assert s[3] is None and s[4] is not None


def test_atr_positive_after_warmup():
    candles = synthetic_candles(n=60, seed=9)
    a = atr(candles, 14)
    assert all(v is None for v in a[:14])
    assert a[14] is not None and a[14] > 0
    assert a[-1] is not None and a[-1] > 0


def test_log_returns():
    r = log_returns([Decimal("100"), Decimal("110")])
    assert len(r) == 1 and r[0] > 0.09


def test_synthetic_quotes():
    candles = synthetic_candles(n=5, seed=1)
    quotes = synthetic_quotes(candles)
    assert all(q.bid < q.mid < q.ask for q in quotes)
