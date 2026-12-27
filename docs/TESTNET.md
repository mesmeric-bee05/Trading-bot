# Test the live adapter on a venue testnet

Live trading is off. The adapter's public checks (connect, price) pass on OKX
and Kraken. The order cycle (submit, query, cancel) is **not yet verified on a
real testnet**. This page gives the exact steps to run that check with free
demo funds.

The check places one small post-only limit buy about 10% below the market,
reads it back, and cancels it. It never sends a market order. It refuses to
send orders to a live venue unless you pass `--allow-mainnet-orders`.

## Recommended venue: OKX demo trading

OKX has a free demo-trading environment. ccxt's sandbox mode for OKX uses it.

### 1. Create demo API keys

1. Sign in at okx.com and switch to **Demo trading** (also called paper
   trading) from the profile or trade menu.
2. Open **API** (or **API keys**) inside demo trading and create a key.
3. Give it **Read** and **Trade** permissions only. Do **not** give
   withdrawal permission; the bot rejects keys with it anyway.
4. OKX requires a **passphrase** when you create the key. Write down all three
   values: API key, secret key, passphrase.

These keys only work in demo trading. They are not your real account keys.

### 2. Give the keys to the bot

Option A: put them in `.env.local` in the project folder. The local run script
loads this file:

```
BREEZY_TESTNET_API_KEY=your-demo-api-key
BREEZY_TESTNET_API_SECRET=your-demo-secret-key
BREEZY_TESTNET_PASSWORD=your-demo-passphrase
```

Option B (no terminal): open the dashboard, go to **Broker & AI**, enter the
API key, secret and passphrase, and click **Save key securely**. Then press
**Verify on demo** in the saved-keys table. The keys are encrypted on the
server with `BREEZY_MASTER_KEY`, are never sent back to the browser, and only
read and trade permissions are accepted. The same check runs as in Option C;
its checks and messages appear under the table.

Option C: set them in the terminal for one session.

Windows PowerShell:

```powershell
$env:BREEZY_TESTNET_API_KEY="your-demo-api-key"
$env:BREEZY_TESTNET_API_SECRET="your-demo-secret-key"
$env:BREEZY_TESTNET_PASSWORD="your-demo-passphrase"
```

macOS / Linux:

```bash
export BREEZY_TESTNET_API_KEY="your-demo-api-key"
export BREEZY_TESTNET_API_SECRET="your-demo-secret-key"
export BREEZY_TESTNET_PASSWORD="your-demo-passphrase"
```

### 3. Run the check (terminal path)

From the project folder. Windows:

```powershell
.venv\Scripts\breezy.exe verify-adapter --venue okx --sandbox
```

macOS / Linux:

```bash
.venv/bin/breezy verify-adapter --venue okx --sandbox
```

(The local run script creates `.venv` for you on first use.)

### 4. Read the result

A good run looks like this:

```
Adapter verification: okx (sandbox) BTC/USDT
------------------------------------------------------------
  [PASS] ccxt_available   ccxt 4.5.99
  [PASS] connect          connected to okx sandbox
  [PASS] public_price     last=...
  [PASS] private_balance  2 asset balance(s) readable
  [PASS] order_submit     ack=ACK ...
  [PASS] order_query      state=acknowledged
  [PASS] order_cancel     cancel accepted

Result: ALL CHECKS PASSED on testnet.
```

- **PASS on everything:** the order path works on this venue's testnet. Record
  the date and ccxt version in `docs/RESULTS.md`. Live trading still stays off
  until a strategy also passes the promotion gate.
- **FAIL on connect or private_balance:** usually a wrong key, wrong secret,
  wrong passphrase, or the key was made on the real account instead of demo
  trading.
- **FAIL on order_submit:** read the error text. Common causes are too small
  an order (below the venue minimum), a missing passphrase, or a symbol that
  is not listed on the demo venue.
- **Safety check failed:** you gave keys without `--sandbox`. Add `--sandbox`
  so the command uses demo trading.

### 5. Clean up

- Delete the demo API key in OKX after the check if you do not need it.
- In the dashboard, press **Delete** on the saved key.
- Remove the three lines from `.env.local` or close the terminal.
- Never share keys in chat, screenshots, or commits. `.env.local` is ignored
  by git.

## Other venues

- **Kraken:** public checks pass (`breezy verify-adapter --venue kraken`).
  Kraken does not offer the same free demo API for spot keys through ccxt, so
  run public checks only and keep live trading off.
- **Binance / Coinbase:** public checks work where the venue is reachable from
  your network (Binance blocks some regions with HTTP 451). They are not the
  recommended testnet for this guide.

## What this does not prove

A passing testnet cycle proves that order submit, query, and cancel work with
the venue API. It does not prove fills, partial fills, timeouts, or real
liquidity. Those need a wider test plan before any real money is used.
