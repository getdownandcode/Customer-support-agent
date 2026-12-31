# Authentication and identity setup (QB-001 part 1)

Part 1 adds the schema and explicit provisioning foundation only. It does **not**
add login UI, OIDC callbacks, sessions, CSRF handling or authorization changes;
current JSON/SSE/admin behavior and the shared demo password remain unchanged.

## What exists now

- `identities` table + `app.models.Identity` / `IdentityRole` with unique
  `(issuer, subject)`, customer FK and server-controlled `customer`/`staff` role.
- `app.services.identity.resolve_identity` for future verified OIDC claims. It
  never reads provider/browser role fields and never binds a new login to demo
  customer 1.
- Explicit terminal provisioning via `app.services.identity.provision_identity`,
  `set_staff_access` and `python -m scripts.provision_identity` (see
  [MIGRATIONS.md](MIGRATIONS.md)).
- Migration upgrade preserves existing seeded operational data and fixes the
  PostgreSQL customer sequence.

## Owner claiming demo data

After reviewing migrations and running them, an operator explicitly links the
owner's verified issuer/subject to the existing demo customer before any login
route is enabled:

```sh
uv run --env-file .env.vercel.local python -m scripts.provision_identity link \
  --issuer <verified-issuer> --subject <verified-subject> --customer-id 1
```

Staff access is granted only with `--staff` or `grant-staff`, and can be revoked
with `revoke-staff`. The CLI refuses to remap an already-bound identity.

## Planned for parts 2 and 3 (not implemented here)

- Part 2: an established OIDC/session library configured via environment
  variables (use current primary docs at implementation time: Authlib's primary
  docs are 1.10, not old 1.5 examples), login/callback/logout, session/CSRF
  handling, authorization dependencies, and replacing fixed customer lookup across
  JSON, SSE and admin routes. Roles are enforced in that auth layer, never from
  client/provider role fields. The library dependency and routes were intentionally
  not added in part 1.
- Part 3: sign-in/account UI, deployment variables, contracts and setup docs.

No cloud identity provider was provisioned and no real credentials or API calls
are needed for this part's tests. Tests use fake claims/database schemas only.
