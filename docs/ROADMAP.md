# Roadmap

This is a staged plan with exit gates. Do not move to the next phase until the gate is met. Nothing here promises profit.

## Phase 0 — Foundation (current state of this repository)

Done: domain types, market data and quality checks, strategies, fail-closed risk engine, OMS with UNKNOWN handling, reconciliation, account/P&L, backtest engine with costs, metrics, PSR/DSR/PBO, walk-forward, sensitivity, trial registry, promotion gate, paper runtime, encryption, key validator, audit chain, redaction, RBAC, control-plane API, CLI, tests, docs, CI, container files.

Exit gate: all tests pass (127); demo paper run reconciles cleanly; audit chain verifies; API isolation tests pass.

## Phase 1 — Data and research hardening

- Recorded real market data (public OHLCV) for 2+ assets and 2+ years; version data snapshots with hashes.
- Data pipeline: gap detection, backfill, staleness alerts, timezone tests.
- Replay engine over recorded market data; corrupted-stream tests.
- Purged combinatorial cross-validation (CPCV) and PBO wired into the CLI.
- Strategy report page: explicitly labels simulated vs paper vs live results and shows trial count, PSR, DSR, PBO, sensitivity.
- Benchmark comparison built into `validate`.

Gate: backtests reproduce bit-for-bit from a clean machine; an injected look-ahead is detected by tests.

## Phase 2 — Paper trading and operations

- Persistent storage: PostgreSQL (or SQLite for single user) for orders, fills, positions, audit; event sourcing via append-only log.
- Scheduler: restart recovery (reconcile before trading), daily reconciliation job, metrics endpoint scraped by Prometheus, Grafana dashboard.
- Alerts with acknowledgement and escalation (email/Telegram) for the runbook events.
- Longer paper runs (≥ 3 months) on live market data for 1-2 strategies; compare paper fills vs backtest fill model.
- Load test OMS; fault injection for crashes at every order state.

Gate: 3 months paper, no unexplained reconciliation difference, kill-switch drill passed, restart drill passed.

## Phase 3 — Controlled live trading (small capital)

- Verify a venue adapter on testnet: order, cancel, partial fill, timeout, reconnect, reconciliation.
- Decide engine path: extend `CcxtConnector` (spot-only, one venue) or integrate NautilusTrader stable 1.x behind `ExchangeConnector` (LGPL review first).
- Explicit live enablement: config flag + second confirmation + admin approval; separate live credentials; IP allowlists; per-order and per-day caps.
- Real-money canary: tiny limits, daily review, 14-day exit gate.
- Legal opinion for the target market and product shape (see RESEARCH.md legal gate).

Gate: legal opinion written down; live adapter tested; canary metrics stable; runbooks tested.

## Phase 4 — Product and paid pilot

- Billing (e.g., M-Pesa Daraja for Kenya): verified idempotent callbacks; lapsed subscription blocks new entries but defines safe exit behaviour for open positions.
- Multi-user onboarding, MFA/passkeys, key onboarding UI that rejects withdrawal permissions, audit viewer, strategy report viewer.
- Monitoring and support tooling; usage-based limits for expensive compute.
- Marketing copy review: no guaranteed-profit claims, prominent risk warnings.

Gate: penetration test findings fixed; licensing cleared; paid pilot with a small cohort.

## Phase 5 — Innovation layer (from the UVP), realistic order

The UVP's full 12-innovation, 35-engineer program is a multi-year research budget. Prioritised, cheaper versions that fit this architecture:

1. **Audit and provenance (CCA/DQIS-lite)**: already hash-chained with Merkle root; add periodic anchoring (e.g., OpenTimestamps) and a provenance record per data snapshot. Cheap, high value.
2. **Data consensus (DQIS-lite)**: add a second/third source for the same symbol, compare prices with a tolerance, quarantine on divergence. No BFT library needed for 2-3 sources.
3. **Toxicity filter (PASS-lite)**: start with observable microstructure features (order-flow imbalance, spread widening, trade-through after fills) and a simple logistic model; measure fill toxicity before and after. No GNN until the simple version proves lift out-of-sample.
4. **Capacity monitor (CAE-lite)**: track realised slippage vs expected by size bucket; block size increases when slippage exceeds 2× expectation. Calibrate impact from own fills.
5. **Tail-risk monitors (TRIS-lite)**: CUSUM change-point on returns; correlation spike monitor; liquidity drop detector; pre-defined de-risking playbook under the kill switch.
6. **Regime-aware validation (SESE-lite)**: walk-forward conditioned on a simple regime label; separate gate thresholds per regime.

Deferred with reasons: microsecond latency fabric (DLF — hardware/systems team and colocation), atomic cross-venue settlement (ACVE — CEXs lack the primitive; business and clearing problem), ZK-ML / federated token network (DRN — research and legal risk), self-evolving strategies (SESE full — explainability and regulatory risk), WASM hot reload (UQEP full — build only when strategy count justifies it).

## Engineering practices to keep

- Every incident produces a regression test.
- Every strategy trial is logged; never report only the winner.
- Never deploy a strategy and an engine change together.
- Keep strategy code free of exchange SDK calls.
- Review any dependency that can read signing keys.
