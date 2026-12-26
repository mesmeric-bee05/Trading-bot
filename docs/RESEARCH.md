# Research and analysis

This document records what was extracted from the two source PDFs, what current top frameworks teach (verified December 2026), and the engineering decisions taken in this repository. It separates facts, decisions, and open questions.

## 1. What the two PDFs say

### 1.1 "Breezy's trading bot blueprint" (44 pages)

The blueprint is four overlapping documents in one file:

1. **Institutional master blueprint** (pages 1-8): hexagonal architecture (adapters → application core → infrastructure), Rust/Python/C++/TS stack, Kafka/Aeron, a full pre-trade risk checklist, OMS/EMS, a strategy interface, backtest result schema, overfitting controls (walk-forward, purged CV, synthetic null data, Deflated Sharpe Ratio, PSR), a paper-trading requirement, STRIDE security model, Vault/HSM, zero-trust network policies, observability alerts, RTO/RPO, an Avellaneda–Stoikov strategy template, a strategy portfolio allocator, and deployment prompts for Kubernetes/Aeron.
2. **Honest practitioner blueprint** (pages 9-12): no bot can promise returns (cites the study where 97% of persistent Brazilian day traders lost money); revenue should come from software subscriptions, not expected trading profit; do not write an engine from scratch, build risk/product/security layers around a proven engine; licensing is a gate; recommended stack is Python + pinned NautilusTrader + FastAPI + PostgreSQL/TimescaleDB + React + Docker; start as a modular monolith; concrete risk limits (0.5% risk per trade, 10% position, 50% exposure, 2% daily loss, 10% drawdown kill, 1% price band, 10 orders/min, 5s data age); order states including `UNKNOWN`; a 10-step build prompt sequence; a promotion gate (positive net after doubled costs, max DD < 15%, stable parameters, no unexplained reconciliation differences); legal gate for Kenya (VSP Act 2025, CMA licensing, Data Protection Act 2019); maintenance cadence and runbooks.
3. **Product/platform blueprint** (pages 13-19): comparison of 3Commas, Cryptohopper, QuantConnect/LEAN, Freqtrade, Hummingbot; product positioning as a risk-controlled trading operating system, non-custodial, trade-only API keys; scope of v1; control/data/research/strategy/risk/execution/observability planes; domain entities (`order_intent`, `risk_decision`, `venue_order`, `fill`, `audit_event`, ...); strategy design rules (trend, mean reversion, volatility targeting, grid, market making); 10-step backtest protocol; AI as a bounded copilot that never touches the order path; subscription packaging; release gates.
4. **Operational SaaS blueprint** (pages 20-37): five layers (connector abstraction, event backbone, strategy engine, deterministic risk plane, persistence); risk plane as circuit breakers + true kill switch; credential rules (never withdrawal rights, AES-256, Pydantic `SecretStr`, rotation); three-stage validation (IS stable regions → walk-forward majority pass/catastrophic veto → untouched OOS); PBO/DSR/CPCV; six prompts (architecture, strategy, risk plane, backtest protocol, security audit, observability, multi-tenant isolation, deployment); maintenance cadence; and the conclusion: "A top-tier trading bot is not a strategy. It is a risk-controlled, event-driven, security-hardened execution platform wrapped around a strategy."

### 1.2 "Breezy's trading bot UVP": Innovation Layer (96 pages)

Defines 12 "beyond institutional grade" innovation prompts with success criteria and a 4-phase, 35-engineer, $4M→$24.6M/year plan:

| Innovation | Idea | Hard targets claimed |
| --- | --- | --- |
| DLF Deterministic Latency Fabric | Rust, CPU isolation, XDP/AF_XDP, PTP, static schedule | p99 tick-to-trade < 5µs, p99/p50 < 2 |
| DQIS Data Quality Immune System | BFT consensus across venues, corporate-action ML, provenance Merkle tree, PIT guardian | 0 silent data errors; gap recovery < 5s |
| CCA Continuous Compliance Automation | Rules-as-Rust-traits, Merkle audit, OpenTimestamps, ZK proofs | pre-trade compliance < 100µs; 95% automation |
| PASS Predictive Adverse Selection Shield | LOB GNN, cross-venue flow, mempool, counterparty graphs | toxicity AUC > 0.85, < 1ms, fill toxicity 30% → < 5% |
| CAE Capacity-Aware Execution | Impact calibration, Thompson-sampling size bandit, interference model | capacity within 20%, +15% risk-adjusted return |
| UQEP Unified Quant-Eng Platform | `#[strategy]` macros, pyo3, WASM hot reload, differential tests | research-to-prod < 1 week, bit-identical results |
| SESE Self-Evolving Strategy Ecosystem | NSGA-III, regime speciation, canary lifecycle | > 50 profitable strategies, alpha decay < 5%/yr |
| ACVE Atomic Cross-Venue Execution | HTLC, Pedersen commitments, threshold signatures, compensation | arb slippage < 2bps, zero leg risk |
| TRIS Tail Risk Immune System | Change-point detection, correlation/liquidity monitors, hedge engine, playbooks | flash crash recall > 80%, hedge deploy < 1s |
| DRN Decentralized Research Network | Federated learning, ZK-ML, token marketplace | ZK verify < 100ms, 50+ contributors |
| NEXUS Core Orchestrator | Event bus coordinating all innovations | cross-innovation response < 10ms |
| Testing/Deployment | Chaos, adversarial, formal verification, 5-stage promotion | recover < 30s; formal zero failures |

### 1.3 Honest gap analysis of the UVP

The UVP is an ambitious research-and-development charter, not a shippable v1. The two PDFs disagree: the blueprint says "no guaranteed returns", "start slow and simple", "do not build HFT or arbitrage with a small team"; the UVP targets microsecond latency, atomic cross-venue settlement, a token network, and >50 self-evolving profitable strategies.

Engineering facts to keep in mind:

- **The UVP's own budget is $4.05M in year 1 and 35 specialised engineers** at full target. Several targets (p99 tick-to-trade < 5µs including XDP and strategy; ZK proofs verifying Sharpe without revealing weights; HTLC atomic fills on CEXs, which do not expose HTLCs) are research problems or depend on venue capabilities that do not exist. CEXs provide no cryptographic atomic settlement primitive; "atomic" cross-venue there is a business/clearing problem, not a smart-contract one.
- **Predicted ROI ($150M revenue year 5) is a plan assumption, not evidence.** The blueprint's own base rate warning applies: most retail day traders lose money, and most strategies decay.
- **Latency arms races are a losing game for a small team** against Citadel/Jump/Two Sigma. A realistic edge for a small team is workflow reliability, risk control, research discipline, and niche symbols/venues, not microseconds.
- **Regulatory fragility increases** with "self-evolving" strategies, copy/marketplace features, and token incentives. A strategy that changes itself without human approval is hard to explain to a regulator and to a customer. The platform should keep a human approval gate for every deployment.

**Decision taken here:** build the *foundation that the blueprint can defend* — the risk plane, OMS, paper trading, validation, security, tenant control plane — with production-quality engineering and tests. Treat the UVP innovations as a later, separately budgeted roadmap (see [ROADMAP.md](ROADMAP.md)), with a few cheap, high-value pieces already reflected in the design: data-quality checks, a hash-chained/Merkle audit trail, regime-aware validation, stress and sensitivity tests, and an architecture (single intent path, event log) that can accept plainer versions of DQIS/PASS/CAE later.

## 2. What the current top frameworks teach (verified December 2026)

Sources are public project documentation; versions change, so pin and re-check before use.

| Framework | State (Dec 2026) | Licence | Lesson to copy | Risk to avoid |
| --- | --- | --- | --- | --- |
| **NautilusTrader** | Stable 1.231.0; 2.0.0rc12 preview | LGPL-3.0 | Event-driven Rust core with Python control, same strategy code for backtest and live | Project says do not run 2.x RCs with real capital; adapters vary by venue; LGPL review needed for commercial distribution |
| **Freqtrade** | 2026.11 | GPL-3.0 | Dry-run as a first-class mode; look-ahead checks; protections; strong crypto candle workflow | Not a general OMS; dry-run is not a matching-engine simulator |
| **Hummingbot** | 2.18.0 | Apache-2.0 | Connectors as separate modules; market-making workflows; paper trade mode | Connector quality varies; configuration complexity |
| **QuantConnect LEAN** | Maintained OSS engine; no verified current engine semver tag | Apache-2.0 | Clear separation of data, algorithm, execution; multi-asset accounting | Cloud/data/brokerage services are separate; pin a tested commit |
| **Jesse** | 3.7.7 | MIT | Clean research → backtest → paper → live progression | A Dec 2026 fix corrected Sharpe/Sortino annualization in some runs — always test your metric code |
| **RaptorBT / Manifold-BT / Tesser** | New 2025-26 Rust-backtest projects | varies | Watch for performance and shared strategy interfaces | Project claims only; no independent production evidence |

**Decision:** the blueprint's recommendation (build on NautilusTrader 1.x for a commercial multi-venue engine) is sound for a later stage. This repository implements a self-contained, well-tested engine and risk layer so that the platform can run today and so that the risk/OMS/validation/security contracts are explicit. Integrating NautilusTrader as an execution adapter later is a clean seam at `ExchangeConnector`; that integration is not done here and is listed in the roadmap.

### Overfitting controls (Bailey / López de Prado)

- **PSR** (Probabilistic Sharpe Ratio): probability that true Sharpe exceeds a benchmark, corrected for skew and kurtosis. Implemented in `backtest/stats.py`.
- **DSR** (Deflated Sharpe Ratio): PSR against the expected maximum Sharpe of N trials. Implemented; the trial registry logs every trial.
- **PBO via CSCV**: probability that the in-sample winner lands below the out-of-sample median. Implemented with deterministic combination capping.
- **Purged walk-forward**: rolling train/test windows with a purge gap ≥ label horizon. Implemented in `walk_forward`.
- **CPCV**: described, not yet implemented; walk-forward with purge covers the minimum gate.

### Avellaneda–Stoikov market making

Reservation price `r = s − q γ σ² (T − t)`; optimal half-spread `δ* = γσ²(T−t)/2 + (1/γ) ln(1 + γ/k)`. Implemented in `AvellanedaStoikovStrategy` with per-bar volatility, hard inventory cap, minimum/maximum spread, and post-only quotes. It is a model, not a venue-ready quoting recipe: tick size, queue position, fees, adverse selection, jumps, and latency decide real P&L.

### Venue test environments and key permissions

| Venue | Test environment | Key rule |
| --- | --- | --- |
| Binance | Spot Test Network | Reading + Spot Trading only; never withdrawals |
| Bybit | Testnet and demo mode (distinct) | Product-specific trade permissions only |
| OKX | Demo trading (`x-simulated-trading: 1`) | Read + Trade only; no Withdraw; IP bind |
| Coinbase | Exchange sandbox; Advanced Trade mock (limited) | `view` + `trade`; transfer disabled |
| Kraken | Spot/Derivatives UAT on request; verify current status | Query + Create/Modify/Cancel; no funding/withdraw |

`connectors/validator.py` enforces the rule: any permission token containing withdraw, transfer, admin, manage, funding, send, or unknown scope is rejected; an empty list is rejected.

### Security baseline

OWASP API Security Top 10 (2023) and NIST SSDF (SP 800-218). Mapping in [SECURITY.md](SECURITY.md).

## 3. Decisions in this build

| Decision | Reason |
| --- | --- |
| Python 3.11+ modular monolith, Decimal money, UTC | Fast to verify, safe arithmetic, blueprint's recommended starting shape |
| Own thin engine instead of NautilusTrader now | No LGPL/commercial question yet; full control of risk/OMS contracts; 127 tests can verify the invariants |
| Fail-closed risk engine in front of *every* intent | The blueprint's single most repeated rule |
| UNKNOWN order state and query-before-retry | Timeouts are the top source of duplicate orders |
| Paper trading reuses risk + OMS | Saves a class of backtest-vs-live bugs |
| Promotion gate defaults to REJECT | Demo strategies on synthetic data fail the gate; that is the expected result |
| Live trading disabled; ccxt adapter marked unverified | No live venue credentials or testnet verification were available; never claim untested behaviour |
| API keys validated and sealed per tenant | 3Commas-style key leaks are the largest practical risk |
| No AI in the order path | Blueprint: AI may explain and suggest, never place or approve orders |
| Self-evolving strategies / tokens / HTLC deferred | High legal, security, and research risk; not defensible in v1 |

## 4. Legal gate (Kenya) — not legal advice

The blueprint's page 10 notes to confirm each point with a Kenyan capital-markets lawyer and on the CMA and CBK sites:

- **Virtual Asset Service Providers Act 2025**: commenced 4 November 2025; regulations gazetted July 2026; transition for existing providers ended 4 November 2026. CMA licenses virtual-asset exchanges, brokers, investment advisers, and managers.
- **Online forex brokers and investment advisers** need CMA licences under the Capital Markets Act.
- **Exposure rises with product shape**: own money only (lowest) → software the user runs with their own keys (unclear) → hosted bot running your strategies on users' accounts (high; may be advice or portfolio management) → signals/copy trading (high) → pooling/holding client money (very high; avoid).
- Also cover the **Data Protection Act 2019** (ODPC registration), tax on revenue, and each exchange's terms.
- **Marketing rule**: never say "guaranteed", "safe income", "never loses", "passive salary", or "AI beats the market". The FCA and CFTC treat such claims as red flags.

**Safe v1 shape** recommended by the blueprint: non-custodial, spot-only, no leverage, one exchange, paper trading, backtesting, risk limits, reporting. Revenue: software subscriptions. Funds stay at the exchange with trade-only keys.

## 5. Open questions

1. Which exchange is lawful and available to Kenyan users for this software? (needs counsel)
2. Does the exact product need a CMA licence? (needs counsel)
3. NautilusTrader 1.x adapter integration: build vs buy vs defer? (roadmap)
4. Which paid market-data and tick history vendors are affordable for the first paid tier?
5. Customer demand and willingness to pay: validate with 10-20 interviews and a paid pilot before building billing.
