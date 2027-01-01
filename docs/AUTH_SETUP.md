# Authentication and identity setup (QB-001)

QuickBite uses provider-agnostic OpenID Connect (OIDC) through **Authlib 1.10**
(`authlib>=1.10,<2` with `httpx2>=2,<3`) using the authorization-code flow with
PKCE (`S256`), discovery issuer checks, JWKS signature verification, and
`iss`/`aud`/`sub`/`exp`/`iat`/`nonce`/`state` validation. Sessions and single-use
OIDC login states are opaque and DB-backed (migration `0003_auth_sessions`).

No cloud identity provider account or live credentials are provisioned by this
repository.

## Environment variables

| Variable | Purpose |
|---|---|
| `PUBLIC_BASE_URL` | Fixed app origin (HTTPS required on Vercel, no path), e.g. `https://your-app.vercel.app`. Callback URI is `<PUBLIC_BASE_URL>/auth/callback`. |
| `OIDC_ISSUER` | Exact provider issuer URL (HTTPS required on Vercel); preserve any trailing slash. Authlib builds the discovery URL, while token verification and identity mapping use the exact issuer. |
| `OIDC_CLIENT_ID` | Registered OAuth/OIDC client ID. |
| `OIDC_CLIENT_SECRET` | Registered OAuth/OIDC client secret (never exposed to clients or logged). |
| `OIDC_SCOPES` | Space-separated scopes; defaults to `openid profile email` and must include `openid`. |
| `OIDC_TIMEOUT_SECONDS` | Bounded outbound timeout for discovery/JWKS/token requests (default `10`, max `30`). |
| `AUTH_SESSION_TTL_SECONDS` | DB session lifetime in seconds (default 7 days, range 60s–30d). |
| `AUTH_LOGIN_STATE_TTL_SECONDS` | Single-use OIDC handshake lifetime in seconds (default 600s, range 60s–3600s). |
| `LOCAL_DEMO_MODE` | Explicit local-only opt-in (`1`) that enables demo customer 1 + local staff admin **only when `VERCEL` is unset/false**. Setting `LOCAL_DEMO_MODE=1` on Vercel fails closed with HTTP 503. |
| `DEMO_ACCESS_PASSWORD` | **Deprecated.** Retained in config parsing only for backwards compatibility; ignored by the auth middleware and never used as a hosted fallback. |

### Google example (documentation only)

When configuring Google as an example OIDC provider:

- `OIDC_ISSUER=https://accounts.google.com`
- Authorized redirect URI: `<PUBLIC_BASE_URL>/auth/callback`
- `OIDC_SCOPES=openid profile email`

Any compliant OIDC provider that supports discovery, authorization-code flow,
PKCE `S256`, and signed ID tokens works without code changes.

## Session, cookie, and CSRF security

- Session cookies are opaque CSPRNG tokens stored only as SHA-256 hashes in
  `auth_sessions`. Cookies are `HttpOnly`, `SameSite=Lax`, `Path=/`, and `Secure`
  on HTTPS / Vercel (`__Host-qb_session` when secure, `qb_session` on local HTTP).
- OIDC handshake binding uses a separate `HttpOnly`, `SameSite=Lax`, `Path=/auth`
  cookie (`qb_oidc_binding`) paired with a single-use SHA-256-hashed row in
  `auth_login_states`. Replayed, expired, or mismatched states are rejected and
  burned before token exchange.
- Login unconditionally rotates any pre-existing session cookie to prevent session
  fixation. Raw provider `access_token`, `refresh_token`, and `id_token` values are
  discarded immediately after extracting verified `iss`, `sub`, and optional display
  name.
- Every unsafe authenticated request (`POST /api/chat`, `POST /api/chat/stream`,
  `POST /api/auth/logout`, `POST /api/admin/refunds/{id}`,
  `POST /api/refunds/preview`, `POST /api/refunds/confirm`) requires the session's
  `X-CSRF-Token` header (returned by `GET /api/auth/me`). Missing/invalid tokens
  return `403` before any route mutation or SSE stream begins.
- Customer tracking GETs (`/api/orders`, `/api/orders/showcase`,
  `/api/chat/{conversation_id}`, `/api/requests` and its details, and
  `/api/notifications`) also require the bootstrapped `X-CSRF-Token` as a session
  binding. Missing/stale tokens return `401`; fetch `/api/auth/me` again before
  retrying. An already-open tab running the pre-upgrade client must reload the page
  to use the current API client. Explicit local demo mode needs no token.
- Current `identities.role` is queried live from PostgreSQL on every request, so
  `revoke-staff` takes effect immediately for existing sessions.

## Authorization model

- Public: `GET /health`, `GET /api/auth/me` (no-store bootstrap), `GET /auth/login`,
  `GET /auth/callback`, and the public chat UI shell/assets (`/`, `/index.html`,
  `/app.js`, `/styles.css`, `/fonts/*`).
- Authenticated customer or staff (scoped to the caller's `customer_id`):
  `GET /api/orders`, `POST /api/chat`, `POST /api/chat/stream`,
  `GET /api/chat/{conversation_id}`, `POST /api/auth/logout`,
  `POST /api/refunds/preview`, `POST /api/refunds/confirm`.
- Staff only (`identities.role == 'staff'`):
  `/api/admin/*`, `/admin`, `/admin.html`, `/admin.js`, and normalized/encoded
  aliases. `WebFiles` also refuses serving admin assets directly.
- Error codes: `401` unauthenticated, `403` unauthorized or CSRF failure, `503`
  missing/invalid auth configuration (fail closed).

## Migrations and owner claiming demo data

Apply migrations explicitly before starting hosted deployments (hosted cold starts
never run migrations):

```sh
uv run --env-file .env.vercel.local python -m scripts.prepare_vercel
uv run --env-file .env.vercel.local python -m scripts.prepare_vercel --check
```

New verified logins call `app.services.identity.resolve_identity` and always get a
new `customer`-role account. Provider/browser role claims are never trusted, and
new logins are never mapped to demo customer 1.

To link an owner's verified issuer/subject to existing demo customer 1 and grant or
revoke staff access (terminal only, no HTTP route):

```sh
uv run --env-file .env.vercel.local python -m scripts.provision_identity link \
  --issuer <verified-issuer> --subject <verified-subject> --customer-id 1 --staff
uv run --env-file .env.vercel.local python -m scripts.provision_identity grant-staff \
  --issuer <verified-issuer> --subject <verified-subject>
uv run --env-file .env.vercel.local python -m scripts.provision_identity revoke-staff \
  --issuer <verified-issuer> --subject <verified-subject>
```

## Local development

`.env.example` and `compose.yaml` set `LOCAL_DEMO_MODE=1` explicitly so local
key-free development keeps working with demo customer 1 and local admin. Set
`LOCAL_DEMO_MODE=0` and fill `PUBLIC_BASE_URL` / `OIDC_*` to exercise the full
OIDC login/session/CSRF flow locally.

## Testing

All auth tests are completely offline using a real local RSA keypair, `joserfc`
signed ID tokens, and `httpx2.MockTransport` behind Authlib 1.10. No live provider
credentials or network access are required.
