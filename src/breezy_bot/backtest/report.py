"""Plain CSV report for a backtest.

One file with three comment-marked blocks so it opens cleanly in a spreadsheet
and is still easy to parse:

    # Summary      -> metric,value
    # Trades       -> ts,side,qty,price,notional,fee,liquidity
    # Equity curve -> ts,equity
"""

from __future__ import annotations

import csv
import io
import json
import math
from typing import Any

from .engine import BacktestResult

HEADER = (
    "# Breezy Trading Bot - backtest report\n"
    "# Explanations only. A backtest is a test on past data, not a forecast or a promise of profit.\n"
)


def _num(v: Any) -> str:
    if isinstance(v, float) and not math.isfinite(v):
        return "nan"
    return str(v)


def backtest_report_csv(
    result: BacktestResult,
    *,
    strategy: str,
    symbol: str,
    interval: str,
    bars: int,
    source: str,
    venue: str = "",
    note: str = "",
) -> str:
    out = io.StringIO()
    out.write(HEADER)
    w = csv.writer(out, lineterminator="\n")

    w.writerow(["# Summary"])
    w.writerow(["metric", "value"])
    w.writerow(["strategy", strategy])
    w.writerow(["params", json.dumps(result.params, sort_keys=True, default=str)])
    w.writerow(["symbol", symbol])
    w.writerow(["interval", interval])
    w.writerow(["bars", bars])
    w.writerow(["source", source])
    w.writerow(["venue", venue])
    w.writerow(["data_hash", result.data_hash])
    for key in sorted(result.metrics):
        w.writerow([key, _num(result.metrics[key])])
    w.writerow(["rejected_count", len(result.rejected)])
    for i, warn in enumerate(result.warnings, 1):
        w.writerow([f"warning_{i}", warn])
    if note:
        w.writerow(["note", note])

    w.writerow([])
    w.writerow(["# Trades"])
    w.writerow(["ts", "side", "qty", "price", "notional", "fee", "liquidity"])
    for f in result.fills:
        w.writerow([
            f.ts.isoformat(), f.side.value, str(f.qty), str(f.price),
            str(f.price * f.qty), str(f.fee), getattr(f, "liquidity", ""),
        ])

    w.writerow([])
    w.writerow(["# Equity curve"])
    w.writerow(["ts", "equity"])
    for ts, equity in result.equity_curve:
        w.writerow([ts.isoformat(), str(equity)])
    return out.getvalue()
