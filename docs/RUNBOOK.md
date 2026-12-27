# Operations runbook

## Environment variables

| Variable | Purpose |
| --- | --- |
| `BREEZY_MASTER_KEY` | Master key for credential encryption (≥ 16 chars; 48+ recommended). Required for API. |
| `BREEZY_API_SECRET` | HMAC key for session tokens (≥ 16 chars). Required for API. |
| `BREEZY_USERS` | Seed users: `user:tenant:role:password;...` (dev/bootstrap only; keep out of shell history in production). |
| `BREEZY_RISK_POLICY` | Path to risk policy YAML (default `configs/risk_policy.yaml`). |
| `BREEZY_DATA_DIR` | Data and audit directory (default `data`). |
| `BREEZY_AUDIT_DIR` | Override for audit directory inside API/engine. |
| `BREEZY_DATABASE_URL` | Optional Supabase/PostgreSQL connection pooler URL. Stores accounts, encrypted connections and risk policies. Keep the password out of git. |

Secrets never go in git, tickets, chat, or prompts. `.env` is ignored.

## Daily

- Review equity, drawdown, daily P&L, reject counts by reason, open orders.
- Check kill-switch state and any circuit-breaker trips; investigate same day.
- Verify reconciliation completed without drift.
- Review failed logins and authorization denials in the audit log.

## Weekly

- Compare live/paper Sharpe and drawdown with the walk-forward distribution. If live performance falls outside the walk-forward band, treat as regime drift: reduce allocation or disable.
- Patch dependencies; review `pip-audit` and secret-scan findings.
- Confirm backups exist (when a database is added).

## Monthly

- Re-run parameter stability; review risk limits against current capital.
- Audit API key permissions and access logs; rotate keys if policy says so.
- Restore a backup and verify.

## Quarterly

- Full walk-forward and OOS re-validation; retire strategies failing the gate.
- Kill-switch drill and incident exercise.
- Credential rotation (venue keys and, where feasible, master key re-seal).
- Legal and regulatory review if features changed (personalization, discretion, or custody change the classification).

## Incident procedures

### 1. Drawdown breach (critical)

1. Kill switch trips automatically by risk rejection; if not, trigger it: `POST /api/v1/killswitch/trigger` with scope `GLOBAL` and a reason.
2. Cancel all open orders at the venue (paper: OMS cancel; live: venue UI or adapter).
3. Decide separately whether to close positions. Stops can fill far from their price; limits reduce losses but do not cap them.
4. Preserve audit log (`data/audit/`). Verify chain: `GET /api/v1/audit` shows `chain_ok`.
5. Root-cause before any reset. Reset requires admin role plus review.

### 2. Key leak or compromise (critical)

1. Disable/delete the API key at the venue immediately (trade-only keys limit damage; never had withdrawal rights).
2. Delete the connection in the control plane; audit the access log.
3. Rotate the key; rotate `BREEZY_MASTER_KEY` and re-seal remaining credentials.
4. Check audit entries and venue order history for unauthorized orders.
5. If the master key may be exposed, treat every sealed credential as compromised.

### 3. Exchange outage / stale data (high)

1. Risk engine rejects with `STALE_DATA`, `MARKET_DATA_UNAVAILABLE`, `VENUE_UNHEALTHY`; no new orders.
2. Confirm the exchange status page and feed reconnection.
3. Do not lower limits to "resume". After recovery, reconcile positions and open orders before resetting any pause.
4. After a data-staleness stop, require a healthy feed window and reconciliation — not one tick.

### 4. Reject storm (high)

1. Check `risk_engine_pretrade_rejections_total` by reason.
2. A single reason spike usually means bad config (`price_collar`, `stale_data`) or a runaway strategy.
3. Pause the strategy; fix the cause; re-arm breakers with an authorized role.

### 5. Bad deployment / rollback

1. Roll back to the previous known-good release (containers tagged by version; keep the previous image).
2. Never deploy a strategy change and an engine change together.
3. Restart with reconcile-on-start enabled; verify positions and open orders.
4. Confirm the audit chain is intact and no duplicate orders exist.

### 6. Database/state loss (Supabase/PostgreSQL)

1. Restore the latest verified backup (Supabase daily backups or point-in-time recovery).
2. Reconcile all accounts against venues before enabling orders.
3. Report the data-loss window (RPO) and recovery time (RTO).
4. If the database is unreachable, the server refuses to start and reports the
   error. It does not fall back to stale local accounts.
5. Broker connections need the same `BREEZY_MASTER_KEY` that encrypted them.
   Changing the key without re-sealing makes saved connections unreadable.

## Kill-switch operations

```bash
# Trigger (trader or admin) — global, venue, symbol, or strategy scope
curl -X POST http://127.0.0.1:8000/api/v1/killswitch/trigger \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"reason": "manual halt after alert", "scope": "GLOBAL"}'

# Status (any role with risk:read)
curl http://127.0.0.1:8000/api/v1/killswitch -H "Authorization: Bearer $TOKEN"

# Reset (admin only)
curl -X POST http://127.0.0.1:8000/api/v1/killswitch/reset \
  -H "Authorization: Bearer $ADMIN_TOKEN" -H "Content-Type: application/json" \
  -d '{"reason": "root cause fixed, reconciled"}'
```

The kill switch is a file (`data/audit/killswitch_<tenant>.json`) read on every order. If the file is corrupt, it fails closed (treated as active).

## Routine validation command

```bash
.venv/bin/breezy validate --strategy vol_trend --bars 2400 --json reports/validation.json
```

Exit code is 0 only when the gate returns `PROMOTE`.
