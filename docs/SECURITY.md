# Security

Security is a control of last resort: a stolen exchange key with withdrawal rights is a total loss; a stolen key with trade-only rights is a limited, recoverable loss; a leaked secret in a log is a key you must now rotate.

## STRIDE threat model and controls

| Threat | Example | Control | Test / evidence |
| --- | --- | --- | --- |
| **Spoofing** | Stolen session token or password | PBKDF2-SHA256 (210k iterations) password hashes; HMAC-SHA256 session tokens with 15-min TTL; uniform login errors | `tests/test_security.py`, `tests/test_api.py` |
| **Tampering** | Change an audit record or an order after the fact | Hash-chained append-only audit log; Merkle root + inclusion proofs; chain verify API | `test_audit_chain_verifies_and_detects_tamper` |
| **Repudiation** | "I did not trigger the kill switch" | Every risk decision, order, fill, login, policy change, and kill-switch action is recorded with actor and tenant | API audit tests |
| **Information disclosure** | API key returned by API, printed in logs, or readable by another tenant | Per-tenant HKDF-derived AES-256-GCM keys, tenant id bound as AAD; API returns masked values only; self-sealing credential object; logging redaction filter; no secrets in error strings | `test_secretbox_tenant_isolation`, `test_connection_onboarding_masks_secret...` |
| **Denial of service** | Brute-force login, API flood, order storm | Token-bucket login limiter (10/min per IP), API limiter (120/min per user), order rate limit, open-order cap, circuit breakers | `test_login_rate_limit`, `test_order_rate_limit`, `test_breakers.py` |
| **Elevation of privilege** | Viewer triggers kill switch, trader edits risk policy, tenant A reads tenant B data | RBAC matrix (`security/rbac.py`); every route checks permission; tenant id comes only from the signed token; object lookups scoped by tenant | `test_tenant_isolation_on_connections`, `test_role_permissions`, `test_kill_switch_flow_and_role_checks` |

## Key management rules

1. **Never grant withdrawal or transfer permission to a bot key.** `validate_key_permissions` rejects those onboarding requests. Use a dedicated sub-account per bot.
2. **Bind IP allowlists** at the venue where supported; never disable that to "make it work".
3. **Master key** (`BREEZY_MASTER_KEY`) lives in the environment or a secrets manager, never in code or git. Generate with `secrets.token_urlsafe(48)`.
4. **Encryption**: per-tenant key = HKDF-SHA256(master, tenant_id); AES-256-GCM with a random 96-bit nonce; tenant id is AAD. A ciphertext cannot be moved to another tenant or decrypted with another master key.
5. **Rotation**: rotate the master key and re-seal credentials; rotate venue keys every 90 days (30 days for high-security deployments). Plan a mass-revocation procedure for a key leak (see runbook).
6. **Secrets never appear** in the browser payload (API masks keys), logs (redaction filter), crash reports, prompts, or strategy code. The ccxt adapter's exception messages return only the exception class name.
7. **Decryption is worker-only.** `ControlPlane.decrypt_secret` is not exposed by any route.

## Control plane controls (OWASP API Security Top 10, 2023)

| Risk | Control in this repo |
| --- | --- |
| API1 Broken Object Level Authorization | Every connection/audit lookup is scoped by `session.tenant_id`; cross-tenant IDs return 404 |
| API2 Broken Authentication | PBKDF2 hashes, signed expiring tokens, uniform login errors, login rate limit |
| API3 Broken Object Property Level Authorization | Response models expose masked keys only; policy schema is validated; no secret fields in outputs |
| API4 Unrestricted Resource Consumption | Rate limiters, backtest `bars` bounded to 5000, audit `limit` bounded to 500 |
| API5 Broken Function Level Authorization | Role checks on every route (`require`), admin-only reset and policy write |
| API6 Unrestricted Access to Sensitive Business Flows | Kill switch and risk-limit writes are audited; live trading is not exposed by the API |
| API7 SSRF | No user-supplied URLs are fetched |
| API8 Security Misconfiguration | Security headers middleware; no wildcard CORS; no debug endpoints |
| API9 Improper Inventory Management | Single documented `/api/v1` surface; deprecations must be logged |
| API10 Unsafe Consumption of Third-Party APIs | Venue data is treated as untrusted: schema/timestamp/range validation in `marketdata`; ccxt exceptions are classified, not echoed |

## NIST SSDF (SP 800-218) alignment

| Practice group | Implemented / recommended |
| --- | --- |
| Prepare (PO) | Security requirements in this document; roles in `rbac.py`; incident runbook in `RUNBOOK.md` |
| Protect (PS) | Secrets in env/KMS, not code; `.env` ignored; least-privilege keys; pinned dependencies (`pyproject.toml` bounds); CI secret scanning recommended |
| Produce (PW) | Tests, input validation (Pydantic), fail-closed defaults, reproducible builds, SBOM generation in CI, signed images (recommended for production) |
| Respond (RV) | Hash-chained audit for forensics; key revocation procedure; vulnerability triage in runbook |

## Supply chain and deployment

- Pin dependency ranges; review lockfiles; run `pip-audit` and a secret scanner in CI (workflow included; network access needed for vulnerability feeds).
- Build containers from a slim base, run as a non-root user, mount no secrets in images.
- Separate paper and live environments with separate credentials; never share an admin account.
- Before launch: independent penetration test and threat-model review (blueprint release gate).
- **Warning from the blueprint**: be wary of bot code from strangers; it may steal keys. This repository is small enough to review. Read the code before you trust it with a live key.

## What is not covered here

- Transit TLS termination is assumed at the reverse proxy; the app itself serves HTTP for local/dev use.
- No MFA/TOTP, no user management endpoints, no SSO: the API is a control-plane foundation, not a complete identity provider. Add MFA before exposing it to the internet.
- No hardware security module / external KMS integration; the master key is an environment secret.
- Live venue adapters are not verified and have not been tested against a testnet.
- Rate limits are per-process in-memory, not distributed.
