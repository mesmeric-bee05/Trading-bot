# Validation and testing protocol

> A backtest is a historical simulation. It is not a forecast. A green promotion gate means the strategy survived a set of rejection tests on one data set; it does not prove future profit.

## Test suite

158 tests run with `.venv/bin/python -m pytest` (about 20 seconds). One extra
test for the PostgreSQL backend runs only when `BREEZY_TEST_DATABASE_URL` is set
and is skipped otherwise. The suite covers:

- **Risk engine** (26 tests): every reason code, fail-closed on missing/stale data, reduce-only exceptions for loss limits, kill switch precedence and persistence, corrupt-file fail-closed, shadow mode, multi-failure reporting.
- **Order management**: risk gate, idempotency, timeout → UNKNOWN → query-only resolution (no blind retry), duplicate-fill guard, maker/taker limit fills, cancel, post-only rejection, reconciliation drift.
- **Backtest**: next-open fill, last-bar intent never fills (no look-ahead), costs reduce returns, limit-touch maker fill and expiry, spot constraints, cash shrink, risk policy in the loop, metric identities, PSR/DSR bounds, PBO = 0 for a dominant strategy, bootstrap.
- **Validation**: walk-forward windows and trial count, insufficient data error, sensitivity bounds, trial registry round-trip, gate promote/reject, allocator weights/caps/correlations.
- **Paper runtime**: shared path end-to-end with reconciliation and audit chain; kill switch halts all orders; policy rejections recorded; stale data blocks.
- **Security**: encryption round-trip/tenant isolation/wrong key, permission validator (10 negative cases), audit tamper detection, Merkle inclusion proofs, redaction filter, RBAC, password hashing.
- **Database storage (optional)**: accounts, encrypted broker connections and risk policies persist through the PostgreSQL backend; duplicate emails are rejected; a restarted service reads them back; corrupt policy rows fall back to the safe default; tenants stay isolated.
- **API**: login success/failure/uniform errors, sign-up validation and duplicate checks, login by email, persistent accounts, token checks, connection onboarding and masking, sealed passphrase, sandboxed verify call, withdrawal permission rejection, cross-tenant isolation, role checks, policy validation, per-tenant kill switch, audit chain and tenant filter, simulated backtest endpoint, paper trading endpoint, 10-market scan endpoint, assistant status/test, login rate limit, security headers.

Run one file at a time while developing: `.venv/bin/python -m pytest tests/test_risk.py`.

## Backtest protocol (minimum)

1. **Define the hypothesis before looking at results.** Write the rule and expected failure mode.
2. **Point-in-time data only.** No look-ahead. For fundamental/event data, apply publication lags. Include delisted assets in universes.
3. **Model costs**: commissions, spread, slippage, funding/borrow, minimum sizes, partial fills. Then run a **doubled-cost stress** test.
4. **Split data chronologically** into in-sample, walk-forward, and a **final untouched holdout**. Never tune on the holdout.
5. **Walk-forward**: rolling train → purge gap → test. Report the distribution across windows, not one number. `validate` defaults to 500 train / 250 test / 24 purge bars for intraday data and 600 / 300 / 24 for daily data (fewer bars per year need longer windows). Override with `--train`, `--test` and `--purge`.
6. **Parameter sensitivity**: run neighbouring parameter sets (±20%). A single-point optimum is fragile.
7. **Log every trial** in `TrialRegistry` (`data/trials.jsonl`). Report PSR, DSR, and PBO, not just the winner.
8. **Compare** against buy-and-hold and cash.
9. **Paper trade** for at least 3 months with real market data before any live capital. Three months proves the system works, not that the edge is real.

## Promotion gate defaults (`backtest/validate.py`)

| Check | Default threshold |
| --- | --- |
| Out-of-sample net return after costs | > 0 |
| OOS median Sharpe | ≥ 0.5 |
| OOS/IS median Sharpe ratio | ≥ 0.7 |
| Worst walk-forward window drawdown | ≤ 15% |
| Parameter degradation (median neighbour vs best) | ≤ 30% |
| Doubled-cost total return | > 0 |
| PSR | ≥ 0.95 |
| Deflated Sharpe Ratio | ≥ 0.90 |
| Trades in OOS | ≥ 20 |

Verdict is `PROMOTE` only if every check passes; otherwise `REJECT` with the blocking list. The defaults are proposed starting values, not a guarantee. The CLI `validate` command on the built-in strategies and synthetic data returns `REJECT` — that is the gate working as intended.

## What the demo run showed (not evidence of edge)

`breezy validate --strategy vol_trend --bars 2400` on synthetic GBM data:

- 7 walk-forward windows, 63 in-sample trials.
- IS median Sharpe 4.70 vs OOS median Sharpe −0.22. The in-sample winner does not survive.
- Parameter sensitivity degradation 0.59; stressed return positive on the full sample (not OOS).
- Gate verdict: **REJECT** (7 of 9 checks failed).

This is exactly the pattern an overfit strategy shows. It is why the gate exists.

## Release gates before live trading (from the blueprint)

- [ ] Strategy rules executable with no hidden manual steps.
- [ ] Backtests use a documented data snapshot and cost model.
- [ ] Out-of-sample and ≥ 3 months of paper results available.
- [ ] Risk limits tested with forced failures.
- [ ] Order duplication, partial fills, timeouts, restarts, and unknown venue status tested.
- [ ] Reconciliation detects intentionally introduced drift.
- [ ] Kill switch works during an exchange/API failure.
- [ ] Secrets do not appear in logs, browser payloads, prompts, or artifacts.
- [ ] Tenant isolation and authorization tests pass.
- [ ] Backup restore demonstrated.
- [ ] Legal opinion obtained for the target market and product shape.
- [ ] Live venue adapter verified on testnet for order, cancel, partial fill, timeout.
- [ ] Customer-facing disclosures describe the algorithm, limitations, fees, conflicts, and human oversight.

## Testing that is still missing

- Recorded-market-data replay tests and deliberately corrupted streams (synthetic and hand-made candles only today).
- Fault-injection across process crashes in every order state (state machine is unit-tested; crash tests are not written).
- Live/testnet connector contract tests (`CcxtConnector` unverified).
- Formal verification (TLA+/Lean), chaos experiments, load tests.
- Independent penetration test.
