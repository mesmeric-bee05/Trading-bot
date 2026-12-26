# What the results mean

This page explains the numbers from the tools in plain words. Read it with
[docs/VALIDATION.md](VALIDATION.md), which describes the test protocol.

> **A backtest is a test on past data, not a forecast.** None of these results
> promise profit. They show how the system behaves and how it rejects weak
> strategies.

## 1. Real market data run (December 2026)

Data: free public candles from OKX, `BTC/USDT`, 1-hour bars, 2500 bars.
Period: 2026-09-13 18:00 UTC to 2026-12-26 21:00 UTC. Data hash: `eda654f8b3aa`.
The data quality check passed (no gaps, duplicates, or outliers).
BTC fell from about 77,300 to about 49,200 USDT in this period (about -36%).

Command:

```bash
breezy backtest --strategy vol_trend --csv data/market/okx_BTCUSDT_1h.csv \
  --symbol BTC/USDT --interval 1h
```

### Backtest: volatility-targeted trend (`vol_trend`)

| Metric | Value | Meaning |
| --- | --- | --- |
| Starting cash | 10,000.00 | Paper capital |
| Ending equity | 9,495.92 | Capital after all costs |
| Total return | -5.04% | Loss over the period |
| Sharpe | -1.72 | Return per unit of risk. Zero or less is poor. |
| Max drawdown | 10.56% | Worst fall from a high point |
| Trades | 14 | Completed round trips |
| Win rate | 28.57% | 4 of 14 trades made money |
| Fees | 131.33 | Trading costs paid |
| Average exposure | 11.94% | Share of capital in the market on average |
| Risk rejections | 360 | Orders blocked by the risk engine |

What happened:

- The strategy made 14 trades. Most lost money because the market fell.
- After a loss day, the daily-loss rule blocked new entries for the rest of that
  day. This is why there were 360 rejections (`DAILY_LOSS_LIMIT`). The risk
  engine did its job: it stopped the loss from growing.
- Costs matter. A 5% loss before fees became worse with $131 in fees.
- This is a simple baseline strategy. It is not expected to make money.

### Buy-and-hold demo: why it made no trades

`buy_and_hold` with 10,000 starting cash showed 0 trades and 0.00% return.
Reason: the default risk policy allows at most 50% of equity in one symbol
(5,000 USDT). The strategy asked to invest 98% (9,800 USDT), so the risk engine
rejected the order (`GROSS_EXPOSURE_LIMIT`). The risk limit blocked it on
purpose. Change the policy only if you understand the added risk.

### Validation and promotion gate

Command:

```bash
breezy validate --strategy vol_trend --csv data/market/okx_BTCUSDT_1h.csv \
  --symbol BTC/USDT --interval 1h
```

| Check | Result | Meaning |
| --- | --- | --- |
| Walk-forward windows | 7 | Separate train/test periods |
| In-sample trials | 63 | Parameter sets tested |
| In-sample median Sharpe | -2.65 | Best-fit performance on training data |
| Out-of-sample median Sharpe | -6.69 | Performance on unseen data |
| Out-of-sample total return | -8.90% | Unseen-data result |
| Worst window drawdown | 3.25% | Passed (limit 15%) |
| PSR | 0.0195 | Probability the true Sharpe is above zero. Needs 0.95. |
| DSR | 0.0000 | PSR adjusted for 14 trials. Needs 0.90. |
| Out-of-sample trades | 12 | Needs at least 20 |

**Verdict: REJECT.** 8 of 9 gate checks failed. Only the drawdown check
passed. This is the correct result:

- The strategy loses money on data it did not see.
- The out-of-sample result is worse than the in-sample result, so tuning
  parameters made the strategy fit the past instead of finding a real edge.
- The sample is small (about 3.5 months, 12 out-of-sample trades).

### Paper trading on the same data

Command:

```bash
breezy paper --strategy vol_trend --csv data/market/okx_BTCUSDT_1h.csv \
  --symbol BTC/USDT --interval 1h
```

- Fills: 26 (more than the backtest because paper fills at the bar close and
  the backtest fills at the next bar's open).
- Ending equity: 9,496.34. Realised P&L: -381.93. Fees: 121.73.
- Rejected intents: 362. Position at end: 0.
- Reconciliation: OK. Audit chain: OK (440 entries).

The paper result is close to the backtest result (both about -5%). Both use
the same risk engine and order manager; only the fill timing and price model
differ slightly.

## 2. Synthetic data run (for comparison)

The same command on generated data (`--bars 2000`, default `--source synthetic`)
gave a total return of +5.38% and Sharpe 1.46. Why the difference? The
synthetic data has a gentle upward drift and a repeating cycle. It is made for
tests, not for judging a strategy. This gap is the main reason to test only on
real market data.

The validation gate also rejects the synthetic demo run (in-sample Sharpe 4.70,
out-of-sample -0.22). That is expected: the gate is built to say no.

## 3. Live adapter verification

Command: `breezy verify-adapter --venue okx --symbol BTC/USDT`

| Check | Result |
| --- | --- |
| ccxt available | PASS (ccxt 4.5.99) |
| Connect to OKX (public, no keys) | PASS |
| Fetch current price | PASS (about 49,229 USDT) |
| Order submit / query / cancel | **NOT TESTED** — no testnet keys were supplied |

The same public checks passed on Kraken. A code review found and fixed two
bugs in the adapter: cancel and order lookup did not pass the trading symbol,
which ccxt needs. The order path is now unit-tested against a fake venue
client, but it has **not** run on a real testnet. To test it, create testnet
keys and run:

```bash
export BREEZY_TESTNET_API_KEY="..."
export BREEZY_TESTNET_API_SECRET="..."
breezy verify-adapter --venue okx --sandbox
```

The command places a small post-only limit buy about 10% below the market,
queries it, and cancels it. It refuses to send orders to a live venue without
the explicit `--allow-mainnet-orders` flag. Live trading stays off until this
check passes and a strategy passes the promotion gate.

## 4. What would need to happen before real money

1. Verify the adapter order cycle on a testnet (`verify-adapter --sandbox`).
2. Find a strategy that passes all promotion gate checks on real data with
   enough out-of-sample trades.
3. Review the risk limits for your own capital.
4. Complete the legal review described in [RESEARCH.md](RESEARCH.md).

Until then, use the system for research and paper trading only.
