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
- **Strategies**: buy-and-hold benchmark, `regime_trend` (trend following with a long-term trend filter, volatility-scaled size and an ATR stop), volatility-targeted trend, mean reversion, and Avellaneda–Stoikov market making.
- **Security**: AES-256-GCM envelope encryption per tenant, API-key permission validator that rejects withdrawal/transfer rights, tamper-evident hash-chained audit log with Merkle proofs, secret redaction in logs, RBAC, rate limiting, tenant isolation.
- **Control-plane API** (FastAPI) for connections, risk policy, kill switch, audit, and backtests.
- **Dashboard** at `/`: create an account or sign in, run a backtest on real or simulated data (1h, 4h or 1d bars, up to 5000 bars), run **paper trading** through the real risk/order path, **test all 10 markets** with the full promotion gate, add **OKX demo keys** and verify the order cycle, see the **AI assistant** status, view risk limits, use the kill switch, and read the audit trail. Download any backtest report as CSV.
- **AI assistant**: built-in plain-language explanations with no key; optional hosted language model when `BREEZY_LLM_API_KEY` is set. It only explains; it never trades or gives investment advice.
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

1. Open PowerShell **in the project folder** (the folder that contains
   `scripts`). For example:

   ```powershell
   cd C:\path\to\Trading-bot
   ```

2. Then run:

   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\run_local.ps1
   ```

If Windows says `The argument 'scripts\run_local.ps1' ... does not exist`, you
are in the wrong folder (for example `C:\WINDOWS\system32`). Close that window,
open PowerShell in the project folder, and run the command again.

The script does these steps on the first run only:

1. Creates a Python environment and installs what it needs.
2. Generates fresh login secrets and a random admin password in `.env.local`
   (this file is not shared or committed).
3. Prints the dashboard address, username, and password.

Open the dashboard address in your browser (default: `http://127.0.0.1:8000/`).
Sign in with the printed credentials, or click **Create account** to make your own
account (name, email, password). The dashboard lets you:

- **create an account** (each account gets a private workspace with its own keys, risk limits and audit trail);
- run a backtest on real market data (public exchange candles) or simulated data;
- choose 1-hour, 4-hour or daily bars, up to 5000 bars (2500 daily bars is about 6.8 years);
- download the result as a CSV report (summary, trades, equity curve);
- **run paper trading** on the same order path as the live engine and see fills, equity, risk rejections and reconciliation;
- **test all 10 markets** (BTC, ETH, SOL, XRP, DOGE, ADA, AVAX, LINK, LTC, DOT) with a full backtest and promotion gate;
- **add OKX demo (testnet) keys** and press **Verify on demo** to check the order cycle from the browser;
- ask the AI assistant to explain the numbers or the last result; **Test hosted AI** shows whether the hosted model is active;
- check the risk limits and turn the kill switch on or off;
- read the audit trail.

Passwords are stored only as salted hashes (never in git). By default they are
in `data/users.json`. If `BREEZY_DATABASE_URL` is set, accounts, broker
connections and risk limits are saved in Supabase/PostgreSQL instead, so they
survive a restart and are shared by every server that uses the same database.
An administrator can also create an account from the terminal:

```bash
.venv/bin/breezy create-user --username "Full Name" --email you@example.com --data-dir data
```

The command asks for the password without echoing it. To change the password of an existing account:

```bash
.venv/bin/breezy set-password --user you@example.com --data-dir data
```

Signed-in users can change their own password in the dashboard **Account** tab.

### Turn on password reset emails (SMTP)

The **Forgot password?** link emails a one-time reset link (valid for 30 minutes)
when SMTP settings are present. Without SMTP settings the dashboard says email is
not set up and shows the safe fallback (change password while signed in, or admin
`set-password`).

Follow these steps to turn on reset emails with Gmail. The same steps are in
[docs/SMTP.md](docs/SMTP.md).

1. Open your Google Account at `https://myaccount.google.com/security`.
2. Turn on **2-Step Verification** if it is off. Gmail app passwords need it.
3. Open `https://myaccount.google.com/apppasswords`. Type a name such as
   `Breezy Trading Bot` and press **Create**.
4. Copy the 16-character app password. Do not use your normal Gmail password.
5. Add these lines to `.env.local` (local run) or to the Vercel project
   environment variables (hosted run):

```
BREEZY_SMTP_HOST=smtp.gmail.com
BREEZY_SMTP_PORT=587
BREEZY_SMTP_USER=you@example.com
BREEZY_SMTP_PASSWORD=your-16-character-app-password
BREEZY_SMTP_FROM=you@example.com
BREEZY_PUBLIC_URL=https://your-public-dashboard-url
```

6. Restart the local server (`bash scripts/run_local.sh`) or press **Redeploy**
   in Vercel so the new values load.
7. Open the dashboard, press **Forgot password?**, enter your account email and
   press **Send reset link**. Check your inbox for the link.
8. Open the link and set a new password. Each link works once and expires in
   30 minutes.

Notes:

- `BREEZY_PUBLIC_URL` must be the public address of the dashboard, for example
  `https://trd-bot-alpha.vercel.app`. The reset link is built from it.
- Never commit `.env.local`. Keep the app password out of git, chat and logs.
- If the email does not arrive, check the spam folder, check that
  `BREEZY_SMTP_USER` and `BREEZY_SMTP_FROM` use the same Gmail address, and check
  that the app password has 16 characters with no spaces.
- Other SMTP providers work too. Set `BREEZY_SMTP_HOST` and `BREEZY_SMTP_PORT`
  to your provider's values. Port 587 uses STARTTLS. Port 465 uses SSL.

The **Order book** tab shows the live public spot book (no API key, no order placed).
In **Paper trading**, tick **Use live order book prices** to fill taker orders at the
current best bid / ask from the live book plus slippage. It is still a simulation.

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

Longer history with the newer `regime_trend` strategy (daily bars, about 6.8
years) and a CSV report:

```bash
.venv/bin/breezy fetch-data --venue okx --symbol BTC/USDT --interval 1d --bars 2500
.venv/bin/breezy backtest --strategy regime_trend --csv data/market/okx_BTCUSDT_1d.csv \
  --symbol BTC/USDT --interval 1d --report-csv reports/regime_trend_1d_report.csv
.venv/bin/breezy validate --strategy regime_trend --csv data/market/okx_BTCUSDT_1d.csv \
  --symbol BTC/USDT --interval 1d
```

The CSV report has three blocks: summary metrics, all trades, and the equity
curve. In the dashboard, click **Download report (CSV)** after a backtest.

For `1d` data, `validate` now uses 600 train bars, 300 test bars and 24 purge
bars per window by default (`--train`, `--test`, `--purge` override this).
On 6.8 years of BTC/USDT daily data this raises the gate score from 6 of 9
checks to 8 of 9; DSR still fails, so the verdict stays `REJECT`. See
[docs/RESULTS.md](docs/RESULTS.md). The default risk policy allows the ten
tested daily markets (BTC, ETH, SOL, XRP, DOGE, ADA, AVAX, LINK, LTC, DOT).
For any other symbol, add it to `allowed_symbols` in
`configs/risk_policy.yaml`; otherwise the risk engine blocks every order with
`SYMBOL_NOT_ALLOWED` and the CLI prints a hint.

Run more symbols (repeat for each market):

```bash
.venv/bin/breezy fetch-data --venue okx --symbol ETH/USDT --interval 1d --bars 2500
.venv/bin/breezy backtest --strategy regime_trend --csv data/market/okx_ETHUSDT_1d.csv \
  --symbol ETH/USDT --interval 1d
.venv/bin/breezy validate --strategy regime_trend --csv data/market/okx_ETHUSDT_1d.csv \
  --symbol ETH/USDT --interval 1d
```

All ten tested markets get `REJECT`; the table is in
[docs/RESULTS.md](docs/RESULTS.md).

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

This checks ccxt, the venue connection, and the public price with no keys.
The same public checks also pass with `--sandbox` (OKX demo host). To run the
full testnet order cycle (submit, query, cancel), set testnet keys and add
`--sandbox`:

```bash
export BREEZY_TESTNET_API_KEY="..."
export BREEZY_TESTNET_API_SECRET="..."
.venv/bin/breezy verify-adapter --venue okx --sandbox
```

The command refuses to place orders on a live venue unless you pass
`--allow-mainnet-orders`. OKX also needs its passphrase:
`BREEZY_TESTNET_PASSWORD`. Step-by-step key creation and troubleshooting are in
[docs/TESTNET.md](docs/TESTNET.md). See [docs/RESULTS.md](docs/RESULTS.md) for
the latest verification result: public checks pass; the order cycle is not yet
verified with real testnet keys.

## AI assistant (optional hosted model)

The dashboard has an **AI assistant** card that explains the metrics, the risk
rules, the testnet steps, and the last result. With no setup it uses built-in
plain-language answers. To use a hosted language model instead, add these to
`.env.local` (or export them before `breezy serve`):

```
BREEZY_LLM_API_KEY=your-api-key
BREEZY_LLM_BASE_URL=https://api.openai.com/v1   # any OpenAI-compatible endpoint
BREEZY_LLM_MODEL=gpt-4o-mini
```

OpenRouter works with the same settings. When `BREEZY_LLM_BASE_URL` is empty,
a key that starts with `sk-or-` uses `https://openrouter.ai/api/v1`
automatically, with `openrouter/free` as the default model (free models need
no credit):

```
BREEZY_LLM_API_KEY=sk-or-v1-...
BREEZY_LLM_BASE_URL=https://openrouter.ai/api/v1
BREEZY_LLM_MODEL=openrouter/free
```

A free model can be busy or rate-limited for a moment; the assistant then
falls back to its built-in answers and shows the provider error. BytePlus
ModelArk also works. When `BREEZY_LLM_BASE_URL` is empty, a key that starts
with `ark-` uses `https://ark.ap-southeast.bytepluses.com/api/v3`: 

```
BREEZY_LLM_API_KEY=ark-...
BREEZY_LLM_BASE_URL=https://ark.ap-southeast.bytepluses.com/api/v3
BREEZY_LLM_MODEL=deepseek-v4-1-flash-261214
```

The ModelArk account must activate the model in the console first. Until then
the API returns `ModelNotOpen` and the assistant uses its built-in answers.
Test the connection from the terminal:

```bash
.venv/bin/breezy assistant --question "What does Sharpe mean?"
```

`mode: llm` means the hosted model answered; `mode: builtin_fallback` means
the provider call failed and the built-in answer was used (the command prints
the provider error). Restart `breezy serve` after you change `.env.local`.
The dashboard shows the same state in its **Hosted AI** card (provider, model,
endpoint) and has a **Test hosted AI** button. With OpenRouter, `mode: llm`
works out of the box on the free model pool. The provider is picked from the key
prefix and endpoint; no strategy code changes when you switch provider.

`BREEZY_LLM_API_KEY` always stays on the server and is never sent to the
browser. Only the question and a small summary of the last backtest result are
sent to the model. If the model call fails, the assistant falls back to its
built-in answers and reports the provider error. The assistant only explains;
it cannot place orders and it does not give investment advice.

Start the control plane and dashboard manually:

```bash
export BREEZY_MASTER_KEY="$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')"
export BREEZY_API_SECRET="$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')"
export BREEZY_USERS="admin:tenant-demo:admin:change-me-now-123"
.venv/bin/breezy serve --port 8000
```

Then open `http://127.0.0.1:8000/` for the dashboard. API docs at `/docs` are
off by default; set `BREEZY_ENABLE_DOCS=1` to turn them on for local use. Log in
with the username and password from `BREEZY_USERS`, or use **Create account**
on the page. Accounts created in
the dashboard are saved in `<data dir>/users.json` (or in
`BREEZY_DATABASE_URL` when set) and survive a restart. `BREEZY_USERS` is only
the bootstrap admin; remove it in production.

### Optional: Supabase (PostgreSQL) storage

Set `BREEZY_DATABASE_URL` to store accounts, encrypted broker connections and
risk limits in Supabase:

```bash
export BREEZY_DATABASE_URL="postgresql://postgres.<project-ref>:<password>@aws-1-<region>.pooler.supabase.com:6543/postgres?sslmode=require"
```

- Use the Supabase **connection pooler** address (Port 6543, IPv4). The direct
  `db.<ref>.supabase.co` address is IPv6 only and does not work on every host.
- URL-encode special characters in the password (`#` → `%23`, `@` → `%40`).
- On start the server creates the tables `breezy_users`, `breezy_connections`
  and `breezy_risk_policies` if they are missing. Row level security is on and
  no rights are given to `anon` or `authenticated`, so the publishable (client)
  key cannot read or write these tables. The server connects with the database
  password, which must stay in `.env.local` or a secrets manager.
- Broker secrets are still encrypted with `BREEZY_MASTER_KEY` before they are
  saved. The database never holds plaintext keys.
- `GET /health` shows `"storage": "supabase-postgres"` when the database is
  active, or `"local-files"` otherwise.
- With `BREEZY_DATABASE_URL` set, `breezy create-user` also writes to the
  database.
- The audit trail and kill-switch files stay in `<data dir>`.

## Publish online

### Option A: Vercel (FastAPI backend)

The repository is ready for Vercel. `main.py` is the entrypoint and
`pyproject.toml` points Vercel at `main:app`. Vercel installs the packages in
`requirements.txt`.

1. In Vercel, open the project from the GitHub repository that contains this
   code, branch `main`.
2. Open **Settings → Environment Variables** and add these values for
   Production (use the **Encrypt** option for secrets):

   | Name | Value |
   | --- | --- |
   | `BREEZY_MASTER_KEY` | long random secret (at least 16 characters) |
   | `BREEZY_API_SECRET` | a second long random secret |
   | `BREEZY_DATABASE_URL` | Supabase pooler URL (port 6543, `sslmode=require`, URL-encoded password) |
   | `BREEZY_LLM_API_KEY`, `BREEZY_LLM_BASE_URL`, `BREEZY_LLM_MODEL` | hosted AI settings (OpenRouter: `https://openrouter.ai/api/v1`, `openrouter/free`) |
   | `BREEZY_SMTP_HOST`, `BREEZY_SMTP_PORT`, `BREEZY_SMTP_USER`, `BREEZY_SMTP_PASSWORD`, `BREEZY_SMTP_FROM` | email reset link (optional) |
   | `BREEZY_PUBLIC_URL` | your Vercel address, for example `https://your-project.vercel.app` |

3. Open **Settings → Deployment Protection** and turn **Vercel Authentication**
   off for Production, or the link asks visitors to log in to Vercel.
4. Push to `main` (or press **Redeploy**). The build log must end with
   `Build Completed`.
5. Open your Vercel address, sign in or create an account, and use the
   dashboard. `GET /health` must show `"storage": "supabase-postgres"`.

Limits on Vercel (serverless):

- The filesystem is read-only except `/tmp`, so `main.py` sets
  `BREEZY_DATA_DIR=/tmp/breezy-data`. Accounts, broker connections and risk
  limits are durable only when `BREEZY_DATABASE_URL` is set.
- The audit trail and kill-switch files are written to `/tmp`. They are not
  shared between function instances and are lost when an instance stops.
- Function instances sleep when idle. The first request after a pause is slower.
- Do not set `BREEZY_ENABLE_DOCS=1` in production.

### Option B: a long-running server (Render, Railway, Fly.io, a VPS, Docker)

Use these when you need durable audit logs and kill-switch files. Start the
server with:

```bash
.venv/bin/breezy serve --host 0.0.0.0 --port 8000
```

or use the included `Dockerfile` and `docker-compose.yml`. Set the same
environment variables as above and keep `BREEZY_DATA_DIR` on a persistent disk.
The repository also includes `.env.example` with every setting.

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
  backtest/                   Engine, metrics, overfitting statistics, walk-forward + gate, report CSV
  security/                   Encryption, audit trail, redaction, RBAC
  observability.py            Prometheus text metrics, JSON logs
  runtime.py                  Paper-trading engine (shared risk/OMS path)
  api/                        FastAPI control plane, auth + user store, tenant-scoped service, dashboard page, assistant
  cli.py                      backtest / validate / assistant / paper / fetch-data / verify-adapter / serve / create-user
scripts/                      run_local.sh and run_local.ps1 for local start
tests/                        Unit, property-style, integration, API, and market-data tests
docs/                         Architecture, research, security, validation, runbook, roadmap
```

## Honest status

| Area | Status |
| --- | --- |
| Risk engine, OMS, kill switch, reconciliation | Implemented and tested |
| Backtester, metrics, DSR/PSR/PBO, walk-forward, promotion gate | Implemented and tested |
| Paper trading runtime | Implemented; demo run over synthetic data passes reconciliation and audit checks. Dashboard page runs the same engine on real or simulated data |
| Accounts and sign-in | Self-service sign-up and login by username or email; salted PBKDF2 hashes in `data/users.json` or Supabase/PostgreSQL when `BREEZY_DATABASE_URL` is set; each account gets a private workspace. Tested at the API level, the sign-up form was checked in a browser, and Supabase persistence was verified across a server restart |
| Control-plane API | Implemented and tested (auth, sign-up, tenant isolation, RBAC, rate limits, paper runs, 10-market scan, encrypted connection keys). Connections and risk limits are saved in Supabase when `BREEZY_DATABASE_URL` is set |
| Dashboard | Implemented at `/`: Backtest, Paper trading, All 10 markets, Broker & AI, Risk & audit. Checked in a browser with login, paper trading on real data, AI status/test and the audit trail. The 10-market scan was verified through the API against the same results in `docs/RESULTS.md` |
| Real market data | Implemented via ccxt public endpoints (OKX, Kraken, Coinbase, Binance). Verified with 2500 OKX BTC/USDT 1h candles; quality check passed |
| Live exchange trading | **Not enabled.** Public and sandbox adapter checks pass on OKX. You can now add OKX demo keys in the dashboard (**Broker & AI**) and press **Verify on demo**. The order cycle is still not verified because no demo keys have been supplied. Live trading stays off |
| Strategies | Deterministic research baselines. `regime_trend` beats `vol_trend` on 6.8 years of daily OKX data and reaches 8 of 9 gate checks on BTC/USDT (DSR still fails). All 10 tested daily markets get `REJECT`; see [docs/RESULTS.md](docs/RESULTS.md). This is expected and correct |
| Report CSV | Implemented in the dashboard and the CLI (`--report-csv`); tested |
| AI assistant | Built-in explanations and optional hosted model; tested. The live server uses OpenRouter (`sk-or-` key, model `openrouter/free`) and returns `mode: llm` in the dashboard. Free models can be briefly busy; the assistant retries once, then falls back to built-in answers and shows the error. BytePlus ModelArk and any OpenAI-compatible endpoint work with the same settings |
| Testnet order-cycle check | Public and sandbox checks pass on OKX. The authenticated order cycle still needs OKX demo keys; add them in the dashboard or follow [docs/TESTNET.md](docs/TESTNET.md). The dashboard also runs the check and shows each result |
| Public hosting | Vercel FastAPI entrypoint (`main.py`, `[tool.vercel] entrypoint = "main:app"`) and `requirements.txt` added and tested. Account, connection and risk data is durable on Vercel only with `BREEZY_DATABASE_URL`; audit/kill-switch files stay in `/tmp` on serverless. A long-running server or Docker keeps them durable |
| Multi-tenant billing, institutional HFT stack | Not built. See [docs/ROADMAP.md](docs/ROADMAP.md) |
| Legal/regulatory | Not settled. A licence review is a gate before any paying user. See [docs/RESEARCH.md](docs/RESEARCH.md) |

## Documentation

- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): components, interfaces, order state machine, failure modes.
- [docs/RESEARCH.md](docs/RESEARCH.md): analysis of both PDFs, current top frameworks (2026), design decisions, gap analysis against the UVP innovation layer, legal gate for Kenya.
- [docs/SECURITY.md](docs/SECURITY.md): STRIDE threat model, controls, OWASP API Top 10 mapping, key management.
- [docs/VALIDATION.md](docs/VALIDATION.md): testing protocol, gate thresholds, how to promote a strategy, what is not proven.
- [docs/RESULTS.md](docs/RESULTS.md): plain-language explanation of the real-data backtest, longer-history run, validation, paper trading, and adapter verification results.
- [docs/TESTNET.md](docs/TESTNET.md): step-by-step guide to create OKX demo-trading keys and run the testnet order-cycle check.
- [docs/SMTP.md](docs/SMTP.md): step-by-step guide to turn on password reset emails (SMTP).
- [docs/RUNBOOK.md](docs/RUNBOOK.md): alerts, incident procedures, maintenance cadence.
- [docs/ROADMAP.md](docs/ROADMAP.md): phased plan from paper to paid pilot, and how to approach the UVP innovations realistically.

## Licence

MIT. See [LICENSE](LICENSE).
