# QB-001 progress

Status: **Parts 1–3 are implemented.** Part 1 landed through PR #17; the
remaining backend/UI changes are delivered with the combined PR #23. See that PR
for merge status. External OIDC setup, hosted environment variables and Production
setup remain with the repository owner; no Production deployment is recorded.

## Stacked deliveries

1. **Part 1 — [PR #17](https://github.com/getdownandcode/Customer-support-agent/pull/17)**
   (`t3/qb-001-part-1-migrations-and-identity`):
   - Locked Alembic 1.x (`alembic==1.20.1`), `migrations/env.py`, frozen explicit
     schema revision `0001_initial_schema` with safe legacy adoption, and
     `0002_identity_sequence` adding `identities` plus forward-only PostgreSQL
     customer sequence sync.
   - `app/services/identity.py` (`resolve_identity`, `provision_identity`,
     `set_staff_access`) and terminal-only `scripts/provision_identity.py`.
   - Docs: [MIGRATIONS.md](../MIGRATIONS.md), [AUTH_SETUP.md](../AUTH_SETUP.md).
2. **Part 2 — [PR #18](https://github.com/getdownandcode/Customer-support-agent/pull/18)**
   (`t3/qb-001-oidc-sessions-and-authorization`):
   - Authlib 1.10 (`authlib>=1.10,<2`, `httpx2>=2,<3`) OIDC authorization-code +
     PKCE `S256` flow against fixed `PUBLIC_BASE_URL` callback.
   - Migration `0003_auth_sessions` (`auth_sessions`, single-use
     `auth_login_states`), SHA-256 hashed opaque tokens, rotation on login, and
     live DB `identities.role` enforcement.
   - `GET /api/auth/me`, `GET /auth/login`, `GET /auth/callback`, CSRF-protected
     `POST /api/auth/logout`, and `AuthGuard` protecting customer APIs/SSE and
     staff-only `/api/admin/*`, `/admin`, `/admin.html`, `/admin.js` (including
     normalized/encoded aliases).
   - Follow-up fix in PR #18: `migrations/env.py` resolves `current_schema()` on
     PostgreSQL when `schema_translate_map` is unset and uses `engine.begin()` so
     CLI upgrades commit in isolated `search_path` schemas without touching
     `public.alembic_version`; updated migration head assertions to
     `0003_auth_sessions`; mocked `main.get_engine` before `TestClient` lifespan
     in `tests/test_auth.py`.
3. **Part 3 — PR #19** (`t3/qb-001-sign-in-and-account-ui`, stacked on PR #18):
   - `web/api.js`: strict `parseAuthMe` / `parseLogoutResponse`, in-memory
     `X-CSRF-Token` attachment on unsafe JSON/SSE/logout calls (omitted in
     explicit local demo), clearing CSRF on 401/logout.
   - `web/auth-ui.js`, `web/index.html`, `web/admin.html`, `web/app.js`,
     `web/admin.js`, `web/styles.css`, `web/view-models.js`, `web/core.js`:
     account/sign-in/sign-out controls, conditional `Local demo` chip and
     staff-only `Admin` link, customer-scoped conversation storage keys cleared
     on sign-out, draft-preserving 401/403 recovery, sanitized auth error copy,
     and staff-gated admin view.
   - `web/tests/auth.test.mjs` and updated `web/tests/controllers.test.mjs` and
     `web/README.md`.

## Remaining before Production release

- Merge the remaining combined release PR after review and passing CI.
- Provision a hosted OIDC provider and set `PUBLIC_BASE_URL`, `OIDC_ISSUER`,
  `OIDC_CLIENT_ID`, and `OIDC_CLIENT_SECRET` in Vercel (keep `LOCAL_DEMO_MODE`
  unset on Vercel; `DEMO_ACCESS_PASSWORD` is deprecated).
- Run `scripts/prepare_vercel.py` against the target hosted PostgreSQL database
  to apply migrations through `0003_auth_sessions`, optionally link demo
  customer 1 and grant staff via `scripts/provision_identity.py`.
- Smoke-test sign-in, ownership isolation, staff access, and logout after merge
  to `main`.


## Combined release

The remaining customer login backend/UI work from PRs #18–#19, guided refunds
from #20–#21 and release fixes from #22 are consolidated into one PR against main.
The component PRs retain their review history and are superseded by that combined
PR. Review and passing CI apply to the complete release revision; the owner
removed the separate manual approval gate.
