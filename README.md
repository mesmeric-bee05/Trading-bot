# Breezy Trading Bot

A risk-controlled, event-driven algorithmic trading platform. Non-custodial, paper-first, and honest about what it cannot promise.

> **Nothing in this repository guarantees profit.** No trading bot can. A backtest is a historical hypothesis test, not a forecast. This project is software engineering, not investment advice. Read [docs/RESEARCH.md](docs/RESEARCH.md) and [docs/VALIDATION.md](docs/VALIDATION.md) before risking any money.

## What this is

This repository implements the engineering core described in the two source blueprints (`Breezy's trading bot blueprint.pdf` and `Breezy's trading bot UVP.pdf`):

- **One order path for backtest, paper, and live**: strategy intent → risk engine → order manager → venue adapter → reconciliation → ledger.
- **Fail-closed risk engine**: every order passes position, notional, exposure, price-collar, loss, drawdown, rate, staleness, venue, and kill-switch checks. Missing data rejects. Reduce-only orders can cut risk; the kill switch blocks everything.
- **Order management**: unique client order IDs, full state machine including `UNKNOWN` for timeouts, "query before retry", duplicate-fill protection, and startup/periodic reconciliation.
- **Paper trading engine** that uses the exact same risk and OMS code as the live path, with a simulated venue.
- **Backtesting with realistic costs**: next-bar-open fills, spread, slippage, fees, maker/taker, spot constraints, limit-touch fills.
- **Overfitting controls**: walk-forward with purge gaps, parameter sensitivity, doubled-cost stress, trial registry, Probabilistic Sharpe Ratio, Deflated Sharpe Ratio, Probability of Backtest Overfitting (CSCV), and a promotion gate that defaults to `REJECT`.
- **Strategies**: buy-and-hold benchmark, volatility-targeted trend, mean reversion, and Avellaneda–Stoikov market making.
- **Security**: AES-256-GCM envelope encryption per tenant, API-key permission validator that rejects withdrawal/transfer rights, tamper-evident hash-chained audit log with Merkle proofs, secret redaction in logs, RBAC, rate limiting, tenant isolation.
- **Control-plane API** (FastAPI) for connections, risk policy, kill switch, audit, and backtests.
- **Dashboard** at `/`: sign in, run a backtest on real or simulated data, see the equity curve and metrics, view risk limits, use the kill switch, and read the audit trail.
- **Real market data**: free public candles from OKX, Kraken, Coinbase, or Binance via ccxt, with no API key. You can also save them as CSV for repeatable backtests.
- **Live adapter check**: `breezy verify-adapter` tests the ccxt adapter against a real venue (public checks) and can run a safe testnet order cycle when testnet keys are given.
- **No custody, no leverage, spot-first** by default. Live trading is off unless explicitly enabled and confirmed.

## Run locally (easiest way)

This starts the dashboard and API on your own computer. It works on macOS and
Linux with bash, and on Windows with PowerShell.

macOS / Linux:

```bash
bash scripts/run_local.sh
```

Windows (PowerShell):

```powershell
powershell -ExecutionPolicy Bypass -File scripts\run_local.ps1
```

The script does these steps on the first run only:

1. Creates a Python environment and installs what it needs.
2. Generates fresh login secrets and a random admin password in `.env.local`
   (this file is not shared or committed).
3. Prints the dashboard address, username, and password.

Open the dashboard address in your browser (default: `http://127.0.0.1:8000/`).
Sign in with the printed credentials. The dashboard lets you:

- run a backtest on real market data (public exchange candles) or simulated data;
- see the equity curve and key numbers;
- check the risk limits and turn the kill switch on or off;
- read the audit trail.

To use a different port: `PORT=8080 bash scripts/run_local.sh` (Windows:
`$env:PORT=8080` before running the PowerShell script). To stop the server,
press `Ctrl+C`. To change the password, delete `.env.local` and run the script
again.

## Quick start (manual)

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev,api,live]"
```

Run the tests:

```bash
.venv/bin/python -m pytest
```

Run a simulated backtest:

```bash
.venv/bin/breezy backtest --strategy vol_trend --bars 2000
```

Run the full validation protocol and promotion gate:

```bash
.venv/bin/breezy validate --strategy vol_trend --bars 2400
```

Run the paper-trading engine:

```bash
.venv/bin/breezy paper --strategy vol_trend --bars 800
```

Use real market data (free public candles, no API key):

```bash
.venv/bin/breezy fetch-data --venue okx --symbol BTC/USDT --interval 1h --bars 2500
.venv/bin/breezy backtest --strategy vol_trend --csv data/market/okx_BTCUSDT_1h.csv --symbol BTC/USDT --interval 1h
```

Or run a backtest directly on live public data without saving it:

```bash
.venv/bin/breezy backtest --strategy vol_trend --source live --market-venue okx --bars 1000
.venv/bin/breezy validate --strategy vol_trend --source live --bars 2400
```

Notes on real data:

- Venues: `okx`, `kraken`, `coinbase`, `binance`. Some venues are blocked in some
  countries (Binance returned HTTP 451 from the build location). If one venue
  fails, try another.
- Symbols use `BASE/QUOTE` form, for example `BTC/USDT` or `ETH/USDT`. Coinbase
  lists `BTC/USD` instead of `BTC/USDT`.
- `--source live` prints the data source, time range, and a data hash. Saved CSV
  files in `data/` make a backtest repeatable.
- Use your own OHLCV CSV (`ts,symbol,open,high,low,close,volume`, ISO timestamps, UTC)
  with `--csv path.csv --symbol BTC/USDT --interval 1h`.

Check the live adapter:

```bash
.venv/bin/breezy verify-adapter --venue okx --symbol BTC/USDT
```

This checks ccxt, the venue connection, and the public price with no keys. To
run the full testnet order cycle (submit, query, cancel), set testnet keys and
add `--sandbox`:

```bash
export BREEZY_TESTNET_API_KEY="..."
export BREEZY_TESTNET_API_SECRET="..."
.venv/bin/breezy verify-adapter --venue okx --sandbox
```

The command refuses to place orders on a live venue unless you pass
`--allow-mainnet-orders`. See [docs/RESULTS.md](docs/RESULTS.md) for the latest
verification result: public checks pass; the order cycle is not yet verified
with real testnet keys.

Start the control plane and dashboard manually:

```bash
export BREEZY_MASTER_KEY="$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')"
export BREEZY_API_SECRET="$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')"
export BREEZY_USERS="admin:tenant-demo:admin:change-me-now-123"
.venv/bin/breezy serve --port 8000
```

Then open `http://127.0.0.1:8000/` for the dashboard, or
`http://127.0.0.1:8000/docs` for API docs. Log in with the username and password
from `BREEZY_USERS`.

## Project layout

```
configs/risk_policy.yaml      Default risk limits (fail-closed)
src/breezy_bot/
  core.py                     Domain types: Decimal money, UTC time, order state machine
  config.py                   Typed risk policy and settings
  events.py                   In-process event bus + hash-chained event log
  marketdata.py               Candles, quality checks, loaders, synthetic data, indicators
  marketdata_live.py          Real public candles from exchanges via ccxt (no API keys)
  connectors/                 Exchange interface, paper simulator, resilience, key validator, ccxt adapter, verify
  strategy/                   Strategy base and the four built-in strategies
  risk/                       Fail-closed pre-trade engine, kill switch, circuit breakers
  oms/                        Order manager and reconciler
  portfolio/                  Account/positions/P&L, risk-parity allocator, correlation
  backtest/                   Engine, metrics, overfitting statistics, walk-forward + gate
  security/                   Encryption, audit trail, redaction, RBAC
  observability.py            Prometheus text metrics, JSON logs
  runtime.py                  Paper-trading engine (shared risk/OMS path)
  api/                        FastAPI control plane, auth, tenant-scoped service, dashboard page
  cli.py                      backtest / validate / paper / fetch-data / verify-adapter / serve
scripts/                      run_local.sh and run_local.ps1 for local start
tests/                        Unit, property-style, integration, API, and market-data tests
docs/                         Architecture, research, security, validation, runbook, roadmap
```

## Honest status

| Area | Status |
| --- | --- |
| Risk engine, OMS, kill switch, reconciliation | Implemented and tested |
| Backtester, metrics, DSR/PSR/PBO, walk-forward, promotion gate | Implemented and tested |
| Paper trading runtime | Implemented; demo run over synthetic data passes reconciliation and audit checks |
| Control-plane API | Implemented and tested (auth, tenant isolation, RBAC, rate limits) |
| Dashboard | Implemented at `/`; checked in a browser with a live-data backtest, risk limits, and audit trail. Kill-switch actions are tested at the API level |
| Real market data | Implemented via ccxt public endpoints (OKX, Kraken, Coinbase, Binance). Verified with 2500 OKX BTC/USDT 1h candles; quality check passed |
| Live exchange trading | **Not enabled.** Public adapter checks pass on OKX and Kraken. The testnet order cycle is not yet verified (needs testnet keys). Live trading stays off |
| Strategies | Simple, deterministic baselines. On real OKX data the promotion gate rejects `vol_trend`; see [docs/RESULTS.md](docs/RESULTS.md). This is expected and correct |
| Multi-tenant billing, institutional HFT stack | Not built. See [docs/ROADMAP.md](docs/ROADMAP.md) |
| Legal/regulatory | Not settled. A licence review is a gate before any paying user. See [docs/RESEARCH.md](docs/RESEARCH.md) |

## Documentation

- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): components, interfaces, order state machine, failure modes.
- [docs/RESEARCH.md](docs/RESEARCH.md): analysis of both PDFs, current top frameworks (2026), design decisions, gap analysis against the UVP innovation layer, legal gate for Kenya.
- [docs/SECURITY.md](docs/SECURITY.md): STRIDE threat model, controls, OWASP API Top 10 mapping, key management.
- [docs/VALIDATION.md](docs/VALIDATION.md): testing protocol, gate thresholds, how to promote a strategy, what is not proven.
- [docs/RESULTS.md](docs/RESULTS.md): plain-language explanation of the real-data backtest, validation, paper trading, and adapter verification results.
- [docs/RUNBOOK.md](docs/RUNBOOK.md): alerts, incident procedures, maintenance cadence.
- [docs/ROADMAP.md](docs/ROADMAP.md): phased plan from paper to paid pilot, and how to approach the UVP innovations realistically.

## Licence

MIT. See [LICENSE](LICENSE).
