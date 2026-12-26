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
- **Control-plane API** (FastAPI) for connections, risk policy, kill switch, audit, and simulated backtests.
- **No custody, no leverage, spot-first** by default. Live trading is off unless explicitly enabled and confirmed.

## Quick start

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev,api]"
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

Use your own OHLCV data (`ts,symbol,open,high,low,close,volume`, ISO timestamps, UTC):

```bash
.venv/bin/breezy backtest --strategy mean_reversion --csv data/BTCUSDT_1h.csv --symbol BTC/USDT --interval 1h
```

Start the control plane:

```bash
export BREEZY_MASTER_KEY="$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')"
export BREEZY_API_SECRET="$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')"
export BREEZY_USERS="admin:tenant-demo:admin:change-me-now-123"
.venv/bin/breezy serve --port 8000
```

Then `POST /api/v1/auth/login` with `{"username": "admin", "password": "change-me-now-123"}` and use the bearer token. API docs are at `http://127.0.0.1:8000/docs`.

## Project layout

```
configs/risk_policy.yaml      Default risk limits (fail-closed)
src/breezy_bot/
  core.py                     Domain types: Decimal money, UTC time, order state machine
  config.py                   Typed risk policy and settings
  events.py                   In-process event bus + hash-chained event log
  marketdata.py               Candles, quality checks, loaders, synthetic data, indicators
  connectors/                 Exchange interface, paper simulator, resilience, key validator, ccxt adapter
  strategy/                   Strategy base and the four built-in strategies
  risk/                       Fail-closed pre-trade engine, kill switch, circuit breakers
  oms/                        Order manager and reconciler
  portfolio/                  Account/positions/P&L, risk-parity allocator, correlation
  backtest/                   Engine, metrics, overfitting statistics, walk-forward + gate
  security/                   Encryption, audit trail, redaction, RBAC
  observability.py            Prometheus text metrics, JSON logs
  runtime.py                  Paper-trading engine (shared risk/OMS path)
  api/                        FastAPI control plane, auth, tenant-scoped service
  cli.py                      backtest / validate / paper / serve
tests/                        127 tests (unit, property-style, integration, API)
docs/                         Architecture, research, security, validation, runbook, roadmap
```

## Honest status

| Area | Status |
| --- | --- |
| Risk engine, OMS, kill switch, reconciliation | Implemented and tested |
| Backtester, metrics, DSR/PSR/PBO, walk-forward, promotion gate | Implemented and tested |
| Paper trading runtime | Implemented; demo run over synthetic data passes reconciliation and audit checks |
| Control-plane API | Implemented and tested (auth, tenant isolation, RBAC, rate limits) |
| Live exchange trading | **Not enabled.** `CcxtConnector` is scaffolding only; it has not been verified against any venue or testnet |
| Strategies | Simple, deterministic baselines. The promotion gate rejects them on synthetic data; this is expected and correct |
| Multi-tenant billing, dashboards, institutional HFT stack | Not built. See [docs/ROADMAP.md](docs/ROADMAP.md) |
| Legal/regulatory | Not settled. A licence review is a gate before any paying user. See [docs/RESEARCH.md](docs/RESEARCH.md) |

## Documentation

- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): components, interfaces, order state machine, failure modes.
- [docs/RESEARCH.md](docs/RESEARCH.md): analysis of both PDFs, current top frameworks (2026), design decisions, gap analysis against the UVP innovation layer, legal gate for Kenya.
- [docs/SECURITY.md](docs/SECURITY.md): STRIDE threat model, controls, OWASP API Top 10 mapping, key management.
- [docs/VALIDATION.md](docs/VALIDATION.md): testing protocol, gate thresholds, how to promote a strategy, what is not proven.
- [docs/RUNBOOK.md](docs/RUNBOOK.md): alerts, incident procedures, maintenance cadence.
- [docs/ROADMAP.md](docs/ROADMAP.md): phased plan from paper to paid pilot, and how to approach the UVP innovations realistically.

## Licence

MIT. See [LICENSE](LICENSE).
