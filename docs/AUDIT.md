# System audit — 27 December 2026

Scope: code, running control plane (`breezy serve` on port 3000), Supabase
database, git repository and promotion gate. Live trading remains off.

## What passed

| Check | Result |
| --- | --- |
| Automated tests | 158 passed, 1 skipped (the live database test passes when run with `BREEZY_TEST_DATABASE_URL`), 1 deprecation warning |
| File permissions | `.env.local` = 600, `data/users.json` = 600 |
| Security headers | `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Cache-Control: no-store` |
| Protected endpoints without a token | `/api/v1/me`, `/api/v1/connections`, `/api/v1/audit`, `/api/v1/risk/policy`, `/metrics` all return 401 |
| Wrong password | 401; sign-up and login are rate limited; errors do not reveal if a username exists |
| Supabase tables | Row level security on; zero grants to `anon` and `authenticated`; the publishable key gets `permission denied` |
| Secrets in tracked files | None after the fix below; `.env.local` and `data/` are git-ignored |
| Gate consistency | All tested strategies stay below 9/9; no threshold was weakened |

## Findings and fixes

1. **High — real password in the public GitHub repository.**
   `tests/test_dashboard_features.py` and `tests/test_supabase_store.py` used the
   owner's real password and email in commits `6f86889` and `6f64430`. The
   repository `mesmeric-bee05/Trading-bot` is public. The current files are fixed
   and use test-only values.
   **Status 28 December 2026:** the dashboard password was changed (the old one
   no longer logs in) and the password was removed from every git commit before
   the force push. `breezy set-password` changes an account password from the
   terminal. **Still open:** the Supabase database password cannot be changed
   from SQL (only a superuser can); reset it in the Supabase dashboard
   (Project Settings → Database → Reset database password), then update
   `BREEZY_DATABASE_URL` in `.env.local` and restart the server. Do not reuse
   the old password. Force-pushing does not remove cached copies of old commits:
   the password was public, so rotating it is the real fix.
2. **Medium — API docs were public.**
   `/docs`, `/redoc` and `/openapi.json` answered without a token and described
   every route. These are now off by default; `BREEZY_ENABLE_DOCS=1` turns them
   on for local development. A test covers the default.
3. **Info — preview shows 403 in a normal browser.**
   The preview link only opens inside the Freebuff Browser panel. This is by
   design and is not a server fault.
4. **Info — access token in the git remote URL.**
   The push remote URL in `.git/config` holds a GitHub token. It is not in the
   repository tree, but it appeared in chat earlier. **Status 28 December 2026:**
   the remote URL no longer holds the token. Create a new token in GitHub and
   delete the old one (Settings → Developer settings → Personal access tokens).

## Known limits (not defects)

- Live exchange trading is disabled. The OKX demo order cycle is not verified
  because no demo keys have been supplied.
- Hosted AI stays on the built-in fallback until a BytePlus model is activated
  in the BytePlus console.
- Rate limits and the metrics registry are per process, not shared across
  instances.
- The audit trail and kill switch are files in `<data dir>`, not in Supabase.
- The audit trail is tamper-evident, not tamper-proof: someone with write access
  to the server files can delete the whole file.

## Promotion gate: 9/9 check

Gate checks: OOS return > 0, OOS Sharpe ≥ 0.5, OOS/IS ratio ≥ 0.7, worst window
drawdown ≤ 15%, parameter stability ≤ 0.3, stressed costs return > 0, PSR ≥ 0.95,
DSR ≥ 0.9, minimum 20 trades.

- 2500 daily BTC/USDT bars (2020-02-22 to 2026-12-26), all 19 grid parameter
  sets: best is 8/9. `regime_trend` (10, 40) has PSR 0.9908 but DSR 0.2304.
  `deflated_sharpe` fails in every case; the best DSR is 0.2733.
- Volume/liquidity trend parameters show the same pattern: PSR passes, DSR
  fails.
- 2500 hourly bars (only 2026-09-13 to 2026-12-26) score 1–2 of 9. The sample is
  too short and costs erase the edge.

Why DSR is low: the deflated Sharpe ratio corrects for how many strategy
variants were tried. With six trials and this return stream, the chance that the
result is luck is too high. A 9/9 pass needs a longer sample (more trades), a
lower number of tried variants, or a stronger edge. Re-running the same grid
with a looser DSR threshold or a hand-picked parameter set would not be a real
pass, so the gate stays unchanged.
