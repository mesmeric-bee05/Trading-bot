# Architecture

## Design goals

1. **Safety over alpha.** The risk plane is independent, deterministic, and fail-closed.
2. **One order path.** Backtest, paper, and live share the same risk engine, order manager, and accounting. Only the venue adapter and data source differ.
3. **Trading facts are append-only.** Every risk decision, order, and fill can be audited.
4. **No custody, no leverage by default.** Spot-first, long-only unless explicitly configured.
5. **Start as a modular monolith.** Add a message bus or Kubernetes only when load requires it.

## Component map

```
Market data ──► Strategy ──► OrderIntent ──► RiskEngine ──► OrderManager ──► ExchangeConnector
 (candles)     (on_bar)      (no venue)     (fail-closed)   (state machine)   (paper / ccxt)
                                                   │                │
                                                   ▼                ▼
                                             AuditLog         Account + Reconciler
                                          (hash chain)        (P&L, positions, drift)

Validation: BacktestEngine ─► metrics ─► walk-forward ─► sensitivity ─► stressed costs
            ─► TrialRegistry ─► PSR/DSR/PBO ─► PromotionGate (PROMOTE / REJECT)

Control plane (FastAPI): auth ─► RBAC ─► tenant-scoped service ─► sealed credentials,
                         risk policy, per-tenant kill switch, audit, simulated backtests
```

| Module | Responsibility | Must not do |
| --- | --- | --- |
| `marketdata` | Canonical OHLCV, quality checks, indicators, synthetic data | Place orders |
| `strategy` | Emit `OrderIntent` from bar close data | Call the venue, bypass risk |
| `risk.engine` | Approve/reject each intent against the policy | Depend on strategy state |
| `risk.killswitch` | Persisted, fail-closed halt flag | Be overridable by the strategy |
| `oms.order_manager` | Idempotent submission, state machine, fills, UNKNOWN resolution | Blindly retry a timed-out order |
| `oms.reconcile` | Compare local vs venue positions and open orders | Auto-trade on drift |
| `portfolio.account` | Positions, realized/unrealized P&L, high-water mark | Decide trades |
| `portfolio.allocator` | Inverse-vol, risk parity, correlation, caps | Promise returns |
| `backtest` | Event-driven simulation, metrics, overfitting statistics, gate | Tune on the holdout |
| `security` | Envelope encryption, audit chain, redaction, RBAC | Store plaintext secrets |
| `api` | Tenant-scoped control plane | Hold exchange signing logic |

## Order path

```
1. Strategy emits OrderIntent at bar close
2. RiskEngine.evaluate(intent, RiskContext) -> RiskDecision (stable reason code)
3. If rejected: order state REJECTED, reason recorded, audit entry
4. OrderManager sends to connector with a unique client_order_id
5. ACK -> ACKNOWLEDGED; REJECT -> REJECTED; timeout -> UNKNOWN
6. UNKNOWN is resolved only by querying the venue (resolve_unknown)
7. Fills are de-duplicated by cumulative filled quantity
8. Reconciler compares local positions/open orders with venue state
```

### Order states

```
CREATED ─► RISK_APPROVED ─► SUBMITTED ─► ACKNOWLEDGED ─► PARTIALLY_FILLED ─► FILLED
   │             │              │              │                │
   ▼             ▼              ▼              ▼                ▼
REJECTED      CANCELED        UNKNOWN ──────────────────────► CANCELED / FILLED / REJECTED
```

Illegal transitions raise `IllegalStateTransition`. `UNKNOWN` is never terminal: the order
blocks further risk until the venue reports its true state.

### Risk checks (in order, all evaluated, first failure is the reason code)

1. `INVALID_ORDER` (structure, positive qty/price)
2. `KILL_SWITCH_ACTIVE` (always wins, including reduce-only)
3. `SYMBOL_BLOCKED`, `SYMBOL_NOT_ALLOWED`, `VENUE_NOT_ALLOWED`, `VENUE_UNHEALTHY`
4. `MARKET_DATA_UNAVAILABLE` (missing price or feed flag false)
5. `EQUITY_UNKNOWN`
6. `STALE_DATA`
7. `PRICE_COLLAR` (deviation from reference price)
8. `MIN_NOTIONAL`, `MAX_ORDER_NOTIONAL`
9. `ORDER_RATE_LIMIT`, `MAX_OPEN_ORDERS`
10. `DAILY_LOSS_LIMIT`, `DRAWDOWN_LIMIT` (reduce-only and position-reducing orders pass)
11. `POSITION_LIMIT`, `GROSS_EXPOSURE_LIMIT`, `LEVERAGE_LIMIT` (reduce-only passes)

`shadow_mode: true` records breaches but approves, so a policy can be validated before enforcement.

## Data model

- `Candle`, `Quote`: immutable, validated OHLC/quotes; UTC only.
- `OrderIntent`: strategy request (symbol, side, qty, type, price, TIF, post-only, reduce-only, reason, strategy id, venue, expiry).
- `Order`: lifecycle, fills, state history, version.
- `Fill`: qty, price, fee, liquidity (`maker`/`taker`), timestamp.
- `RiskDecision`: approved flag, reason, all checks with headroom, check id, shadow flag.
- `Account`: signed positions, average entry, cash, realized P&L, fees, equity curve, peak equity, day-start equity.
- `AuditLog`: JSONL entries `{seq, ts, event_type, tenant_id, actor, payload, prev_hash, hash}`.

## Failure modes and behaviour

| Failure | Behaviour |
| --- | --- |
| Missing or stale price | Order rejected (`MARKET_DATA_UNAVAILABLE` / `STALE_DATA`) |
| Venue timeout on submit | Order `UNKNOWN`; query the venue; never resubmit |
| Venue disconnect | Risk rejects with `VENUE_UNHEALTHY`; breaker records failures |
| Kill switch file corrupt | Treated as ACTIVE (fail closed) |
| Reconciliation drift | Report `ok=False`; operational rule: halt new orders and review |
| Risk context unknown (equity/limits) | Rejected |
| Process restart | Kill switch state persists on disk; reconcile before trading |
| Duplicate fill event | Ignored (cumulative filled qty guard) |

## Backtest execution model

- Decisions use only bars up to and including the current close (no look-ahead).
- Market intents fill at the **next bar's open** with half-spread + slippage and taker fee.
- Limit intents fill at the **limit price** (maker fee) only if the next bar's range touches it; otherwise they are canceled after one bar.
- Buys shrink to available cash (no leverage). Sells without a position are rejected unless `allow_short=True`.
- Optional `RiskPolicy` runs the exact live risk engine at execution time.
- `BacktestResult` records data hash, params, fills, trade P&L, rejections, warnings.

Known model limits: bar data cannot show queue position or intra-bar path; limit fills are
optimistic; market impact is not modelled beyond spread/slippage. See [VALIDATION.md](VALIDATION.md).

## Control plane API

| Route | Permission | Notes |
| --- | --- | --- |
| `POST /api/v1/auth/login` | public (rate limited) | PBKDF2 password check, HMAC token, 15 min TTL |
| `GET /api/v1/me` | authenticated | Tenant and role come from the token only |
| `POST/GET/DELETE /api/v1/connections` | `connections:*` | Keys validated, sealed per tenant, returned masked only |
| `GET/PUT /api/v1/risk/policy` | `risk:read` / `risk:write` | Admin-only write, schema validated |
| `GET/POST /api/v1/killswitch`, `/trigger`, `/reset` | `risk:read`, `killswitch:trigger`, `killswitch:reset` (admin) | Per tenant, audited |
| `GET /api/v1/audit` | `audit:read` | Chain verification + Merkle root, tenant filtered |
| `GET /api/v1/strategies`, `POST /api/v1/backtests` | `backtests:run` | Simulated data only, response marked `simulated: true` |
| `GET /metrics` | `audit:read` | Prometheus text exposition |

## Scaling path

Start: one process, SQLite/JSONL files, in-memory bus. When needed: PostgreSQL + TimescaleDB for events/ticks, Kafka for durable replay, Redis for hot state, separate risk service with a shared-memory limit snapshot, Kubernetes with one worker per tenant for premium tiers. The interfaces in `connectors/base.py`, `risk/engine.py`, and `oms/order_manager.py` are the seams for that split.
