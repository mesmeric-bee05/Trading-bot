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

## 2. Longer history (6.8 years) and the new strategy

Short samples hide too much. This run uses 2500 **daily** bars from OKX,
`BTC/USDT`, from 2020-02-22 to 2026-12-26 (data hash `d83da843bf47`). The data
quality check passed. Over this period BTC rose from about 9,650 to about
49,300 USDT, and it had a long bear market in 2022.

Commands:

```bash
breezy fetch-data --venue okx --symbol BTC/USDT --interval 1d --bars 2500
breezy backtest --strategy regime_trend --csv data/market/okx_BTCUSDT_1d.csv \
  --symbol BTC/USDT --interval 1d --report-csv reports/regime_trend_1d_report.csv
```

The new strategy is `regime_trend`. It is long-only and simple:

- It buys only when the price is above its 100-day average **and** the 10-day
  average is above the 50-day average (the trend and the long trend agree).
- It sizes the position as `min(20% of equity, 18% / recent volatility)`. When
  the market is calm it holds a small position; when volatility jumps it
  shrinks, so a crash cannot take a large share of the account.
- It exits on a trend break, a regime break, or when the price falls 2.5 ATR
  below the entry price.
- It uses daily bars only and the same risk engine as every other strategy.

The CSV report has three blocks: summary metrics, all trades, and the equity
curve. You can also download it from the dashboard.

| Metric | `vol_trend` | `regime_trend` |
| --- | --- | --- |
| Total return | +43.91% | **+77.42%** |
| Ending equity | 14,391.14 | **17,742.10** |
| Sharpe | 0.91 | **1.12** |
| Max drawdown | 9.93% | **8.43%** |
| Trades | 83 | 38 |
| Win rate | 78.31% | 57.89% |
| Fees | — | 175.02 |
| Risk rejections | 0 | 0 |

`regime_trend` made more money with less drawdown and fewer trades, and it
stayed under the 10% drawdown limit. Average exposure was 9.2%: it sat in cash
most of the time. That is the point of the volatility sizing.

### Validation and promotion gate (daily data)

Command:

```bash
breezy validate --strategy regime_trend --csv data/market/okx_BTCUSDT_1d.csv \
  --symbol BTC/USDT --interval 1d
```

| Check | Result | Threshold | Pass? |
| --- | --- | --- | --- |
| Out-of-sample return | +23.59% | > 0 | PASS |
| Out-of-sample median Sharpe | 0.72 | >= 0.5 | PASS |
| OOS / IS Sharpe ratio | 0.53 | >= 0.7 | FAIL |
| Worst window drawdown | 3.45% | <= 15% | PASS |
| Parameter stability | degradation 0.15, stable 1.00 | <= 0.3 | PASS |
| Doubled-cost return | +87.16% | > 0 | PASS |
| PSR | 0.9785 | >= 0.95 | PASS |
| Deflated Sharpe (DSR) | 0.0847 | >= 0.90 | FAIL |
| Out-of-sample trades | 16 | >= 20 | FAIL |

**Verdict: REJECT (6 of 9 checks passed).** `vol_trend` on the same daily data
passes 5 of 9 checks and is also rejected. These numbers used 500 train bars
and 250 test bars per window. The next section uses the longer daily split
that is now the default.

Why it still fails:

- The out-of-sample Sharpe (0.72) is only 53% of the in-sample Sharpe (1.36).
  Choosing parameters on the training window flattered the result.
- The deflated Sharpe is low. After allowing for the seven recorded parameter
  sets, the edge is not strong enough to rule out luck.
- With only 16 out-of-sample trades, the sample is too small to trust.
- The whole period was a rising market. A long-only rule gains from that. It
  is not proof that the rule will work in the future.

One more lesson from testing: a fixed-size version of this rule reached a 10.5%
account drawdown, and the risk policy then blocked new entries for the rest of
the test (`DRAWDOWN_LIMIT`). This is the fail-closed design working as intended:
after a 10% drawdown the bot waits for a person to review it. The defaults
above stay under the limit.

A `validate` pass is still required before any promotion. Until then, research
and paper trading only.

### 2.1 Better gate score with daily walk-forward windows

Daily bars give far fewer observations than hourly bars. With 500 train and
250 test bars, each unseen window was only about 8 months and held too few
trades. The `validate` command now uses **600 train bars, 300 test bars and
24 purge bars** by default for `1d` data (about 20 months train, 10 months
test). Other intervals keep 500/250/24. `--train`, `--test` and `--purge`
still override the defaults. No gate threshold was changed.

Result on the same BTC/USDT daily file:

| Check | Before (500/250) | Now (600/300) | Threshold | Pass? |
| --- | --- | --- | --- | --- |
| Out-of-sample return | +23.59% | +32.25% | > 0 | PASS |
| OOS median Sharpe | 0.72 | 0.93 | >= 0.5 | PASS |
| OOS / IS Sharpe ratio | 0.53 | **0.73** | >= 0.7 | PASS |
| Worst window drawdown | 3.45% | 3.69% | <= 15% | PASS |
| Parameter stability | 0.15 | 0.15 | <= 0.3 | PASS |
| Doubled-cost return | +87.16% | +87.16% | > 0 | PASS |
| PSR | 0.9785 | 0.9899 | >= 0.95 | PASS |
| Deflated Sharpe (DSR) | 0.0847 | 0.2867 | >= 0.90 | **FAIL** |
| Out-of-sample trades | 16 | **21** | >= 20 | PASS |

**Verdict: REJECT (8 of 9 checks passed, up from 6 of 9).**

- The unseen windows now hold more trades and a longer test period, so the
  result is less noisy. The ratio and trade-count checks pass.
- DSR still fails. The gate deflates the result for the number of walk-forward
  trials (six windows here). The unseen edge is not strong enough to rule out
  luck after that penalty. This check is meant to be hard.
- The gate verdict stays `REJECT` until all nine checks pass. We did not lower
  any threshold to force a pass.
- The DSR trial set now comes from the current validation run only, so a later
  run on another market cannot change this result.

The command is unchanged:

```bash
breezy validate --strategy regime_trend --csv data/market/okx_BTCUSDT_1d.csv \
  --symbol BTC/USDT --interval 1d
```

### 2.2 Trying for 9 of 9: the gate stays honest

The only failing check on BTC is the deflated Sharpe ratio (DSR). We did **not**
lower any threshold, drop a check, or select a friendlier trial set to make it
pass.

How far away is it? The current run deflates with 6 walk-forward trials and
gives DSR 0.2867. If every in-sample parameter fit is counted as a trial (the
actual number of choices the walk-forward made is 54), the penalty is larger:
DSR 0.0161 with SR0 0.1021 instead of 0.0660. So the current 0.2867 is already
the generous reading. Reaching 0.90 needs a stronger, more repeatable edge on
unseen data, not a looser check. The verdict stays **REJECT (8 of 9)**.

## 3. More symbols (10 daily markets)

The same strategy and protocol were run on nine more OKX daily markets. Data:
free public OKX candles, up to 2500 daily bars (SOL, AVAX and DOT have listed
shorter histories: 2279, 2287 and 2318 bars). The default risk policy now lists
all ten markets in `allowed_symbols`. Before that, the fail-closed risk engine
blocked every order for symbols not on the list (`SYMBOL_NOT_ALLOWED`). The CLI
now prints a hint when this happens.

Commands per market (example for ETH/USDT):

```bash
breezy fetch-data --venue okx --symbol ETH/USDT --interval 1d --bars 2500
breezy backtest --strategy regime_trend --csv data/market/okx_ETHUSDT_1d.csv \
  --symbol ETH/USDT --interval 1d
breezy validate --strategy regime_trend --csv data/market/okx_ETHUSDT_1d.csv \
  --symbol ETH/USDT --interval 1d
```

| Market | Bars | Full test return | Sharpe | Max DD | Trades | Gate | OOS return | OOS median Sharpe | OOS trades | DSR |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| BTC/USDT | 2500 | +77.42% | 1.12 | 8.43% | 38 | 8/9 | +32.25% | 0.93 | 21 | 0.287 |
| ETH/USDT | 2500 | +49.91% | 0.78 | 10.35% | 28 | 6/9 | +25.84% | 0.65 | 25 | 0.241 |
| SOL/USDT | 2279 | +81.27% | 1.31 | 10.09% | 24 | 7/9 | +31.57% | 0.59 | 27 | 0.128 |
| XRP/USDT | 2500 | +18.73% | 0.36 | 11.98% | 34 | 5/9 | +15.11% | -0.04 | 31 | 0.015 |
| DOGE/USDT | 2500 | +122.96% | 0.58 | 11.01% | 31 | 5/9 | +11.50% | -0.39 | 34 | 0.000 |
| ADA/USDT | 2500 | +72.77% | 1.07 | 10.42% | 31 | 5/9 | +28.23% | 0.30 | 26 | 0.007 |
| AVAX/USDT | 2287 | +52.68% | 0.92 | 10.06% | 26 | 5/9 | +40.60% | 0.61 | 18 | 0.323 |
| LINK/USDT | 2500 | +23.64% | 0.44 | 10.58% | 28 | 7/9 | +18.81% | 0.62 | 35 | 0.022 |
| LTC/USDT | 2500 | +19.34% | 0.38 | 11.02% | 24 | 4/9 | -7.57% | -0.15 | 39 | 0.001 |
| DOT/USDT | 2318 | +15.31% | 0.44 | 10.92% | 10 | 4/9 | +3.18% | -0.46 | 15 | 0.004 |

**Verdict: REJECT on all 10 markets.** This is the honest result:

- The full-period test is positive on every market, but the market rose over
  most of this period. That is not evidence of an edge.
- On unseen data the strategy is not stable: median Sharpe ranges from -0.46
  to 0.93, and the OOS/IS ratio fails on 8 of 10 markets.
- Every DSR is far below 0.90 (best 0.323 on AVAX). The gate's anti-luck check
  rejects all of them.
- Nine of ten markets reached the 10% drawdown limit at some point in the full
  test, and the risk engine then blocked new entries (`DRAWDOWN_LIMIT`). Only
  BTC stayed under 10%. The blocked entries are shown as rejections in the
  backtest output. This is the fail-closed design working as intended; it also
  means the full-period numbers after that point sit in cash.
- The strategy is a simple long-only trend baseline. Different markets need
  different parameters, and chasing that per market would increase the
  multiple-testing problem. Treat all ten results as research, not as picks.

## 4. Synthetic data run (for comparison)

The same command on generated data (`--bars 2000`, default `--source synthetic`)
gave a total return of +5.38% and Sharpe 1.46. Why the difference? The
synthetic data has a gentle upward drift and a repeating cycle. It is made for
tests, not for judging a strategy. This gap is the main reason to test only on
real market data.

The validation gate also rejects the synthetic demo run (in-sample Sharpe 4.70,
out-of-sample -0.22). That is expected: the gate is built to say no.

## 5. Live adapter verification

Command: `breezy verify-adapter --venue okx --symbol BTC/USDT`

| Check | Result |
| --- | --- |
| ccxt available | PASS (ccxt 4.5.99) |
| Connect to OKX (public, no keys) | PASS |
| Fetch current price | PASS (about 49,529 USDT) |
| Order submit / query / cancel | **NOT TESTED** — no testnet keys were supplied |

The sandbox mode was also checked without keys: `--sandbox` connected to OKX
sandbox, fetched a price (about 49,532 USDT), and skipped the order cycle for
the same reason. Public and sandbox checks pass; the authenticated order cycle
still needs your OKX demo-trading keys.

The same public checks passed on Kraken. A code review found and fixed two
bugs in the adapter: cancel and order lookup did not pass the trading symbol,
which ccxt needs. The order path is now unit-tested against a fake venue
client, but it has **not** run on a real testnet. You can now add OKX demo keys
in the dashboard (**Broker & AI → Save key securely**, then **Verify on demo**).
The keys are encrypted on the server and only read/trade permissions are
accepted; the dashboard shows each check and its result. The terminal path
still works: create testnet keys and run:

```bash
export BREEZY_TESTNET_API_KEY="..."
export BREEZY_TESTNET_API_SECRET="..."
breezy verify-adapter --venue okx --sandbox
```

The command places a small post-only limit buy about 10% below the market,
queries it, and cancels it. It refuses to send orders to a live venue without
the explicit `--allow-mainnet-orders` flag. Live trading stays off until this
check passes and a strategy passes the promotion gate.

## 6. Hosted AI assistant check

The hosted model now uses **OpenRouter** on the server side only, in
`.env.local` (not committed). The base URL is `https://openrouter.ai/api/v1`.
The assistant code picks the provider from the key prefix and endpoint, so
OpenRouter, BytePlus ModelArk and any OpenAI-compatible endpoint share one
client; no strategy code changes when you switch provider.

With `BREEZY_LLM_MODEL=openrouter/free` the key (free tier, no credit) answers
through the free model pool. Checked on the live server: `/api/v1/assistant`
returned `mode: llm` with an answer about the sample backtest result. A free
model can be briefly rate-limited or return empty content; the assistant then
retries once and falls back to its built-in answers with the provider error.

The earlier BytePlus ModelArk key was valid but the account had no activated
model (`ModelNotOpen`), so it needed payment. OpenRouter replaced it.

To switch models:

1. Change `BREEZY_LLM_MODEL` in `.env.local` (for example a different
   `:free` model from the OpenRouter model list).
2. Restart `breezy serve` so it reads `.env.local` again.
3. Test from the terminal:

```bash
.venv/bin/breezy assistant --question "What does Sharpe mean?"
```

`mode: llm` means the hosted model answered. `mode: builtin_fallback` means
the provider call failed and the built-in answer was used; the command prints
the provider error. The assistant only explains; it never trades and never
gives investment advice. Only the question and a small safe summary of the
last backtest go to the model. The key never goes to the browser.

The dashboard has a **Hosted AI** card and a **Test hosted AI** button. On the
live server they show `OpenRouter · openrouter/free` as configured, and the
test returns `mode: llm` when a free model answers. If the free pool is busy
the test shows `builtin_fallback` with the provider error and the assistant
still gives a built-in answer. This was checked in a browser.

## 7. Dashboard: accounts, paper trading and the 10-market test

### Accounts

- The dashboard has a **Create account** form (name, email, password). Each
  new account gets its own private workspace (tenant) with its own risk limits,
  connections and audit trail.
- Login works with either the name or the email, in any letter case.
- Passwords are stored only as salted PBKDF2 hashes in `data/users.json` (not
  committed). The sign-up form was checked in a browser, including the
  duplicate-account error. Account creation, persistence and login were also
  tested at the API level.
- `BREEZY_USERS` in `.env.local` stays as the bootstrap admin.
  `breezy create-user` can also add an account from the terminal.
- **Supabase storage:** accounts, broker connections and risk limits are saved
  in Supabase PostgreSQL (pooler `aws-1-eu-west-1`, Port 6543). On startup the
  server reported `storage: supabase-postgres`. Login, sign-up, duplicate
  rejection and a saved connection were checked through the API. The connection
  was still there after a server restart. A test connection row held only
  encrypted data (the plaintext secret did not appear in the table). The
  publishable key could not read the tables (`permission denied`): row level
  security is on and `anon` has no grants. The test rows were removed after
  the check.

### Paper trading page

Re-run on real OKX daily candles, BTC/USDT, 2500 bars, starting cash 10,000:

| Measure | Value |
| --- | --- |
| Ending equity | $17,332.24 |
| Total return | +73.32% |
| Realised P&L | $7,507.02 |
| Fees paid | $174.78 |
| Fills | 69 |
| Risk rejections | 0 |
| Reconciliation | OK |
| Audit chain | intact |

The full-period backtest in section 2 shows +77.42% and 38 trades. The small
difference is expected: the paper venue fills at the bar close, the backtest
fills at the next bar's open, and 69 fills are entries plus exits. Both use the
same risk engine and order manager; only the venue and fill model differ.

### All 10 markets

The **All 10 markets** page runs a full backtest and the complete promotion gate
on each of the 10 allowed markets (from saved CSV files, or free public candles
when no file is present). The live server completed all 10 in 32.6 seconds and
reproduced the table in section 3 exactly: BTC 8/9, ETH 6/9, SOL 7/9, XRP 5/9,
DOGE 5/9, ADA 5/9, AVAX 5/9, LINK 7/9, LTC 4/9, DOT 4/9. All 10 verdicts are
**REJECT**. Each dashboard scan also records its walk-forward trials in
`data/trials.jsonl` with tag `dashboard_scan`.

### Browser check

A browser check on the live server covered: login as the new account, switching
tabs, a paper-trading run on real data, the Hosted AI status and test, and the
duplicate-account message on sign-up. There were no console errors.

## 8. What would need to happen before real money

1. Verify the adapter order cycle on a testnet (`verify-adapter --sandbox`).
   Step-by-step key creation is in [TESTNET.md](TESTNET.md).
2. Find a strategy that passes all promotion gate checks on real data with
   enough out-of-sample trades.
3. Review the risk limits for your own capital.
4. Complete the legal review described in [RESEARCH.md](RESEARCH.md).

Until then, use the system for research and paper trading only.
