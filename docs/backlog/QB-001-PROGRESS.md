# QB-001 progress — part 1

Status: **QB-001 is not complete.** Part 1 is in [PR #17](https://github.com/getdownandcode/Customer-support-agent/pull/17)
and requires the review fixes below. Parts 2 and 3 remain planned; no login
routes/UI, session enforcement or deployment auth changes are enabled yet.

## Review fixes before accepting part 1

- Apply the same hosted TLS/pooler settings to the direct Alembic CLI.
- Validate full legacy check expressions, indexes and foreign-key targets;
  refuse incompatible extra constraints instead of relying on object names.
- Lock customer inserts during sequence synchronization and only advance a sequence;
  never rewind an ahead sequence. Reject missing sequences in the seed helper.
- Reject NUL bytes in identity claims/names and keep provisioning free of DDL.
- Test adoption from a separate pre-Alembic schema snapshot, not migrations themselves.

## Still required for the full ticket

2. Hosted OIDC login/callback/logout, server-side sessions, CSRF protection and
   authenticated customer/staff dependencies across JSON, SSE and admin pages.
3. Sign-in/account UI, deployment settings and setup docs, plus fake-provider,
   ownership/session/CSRF and UI tests. Review and test each stacked delivery.

## Part 1 deliverables

- Locked Alembic 1.x (`alembic==1.20.1`) with `alembic.ini`, `migrations/env.py`,
  explicit historical revisions and `app.db.upgrade_database` / `init_db` entrypoints
  supporting engines, injected connections and isolated schemas.
- Fresh PostgreSQL/SQLite baseline initialization plus safe PostgreSQL adoption of
  the existing seeded legacy schema; partial/damaged legacy schemas are refused
  without stamping; upgrades preserve customers, orders/items, refunds, tickets,
  messages and policy vectors.
- `0002_identity_sequence`: `identities` table (unique issuer/subject, customer FK,
  server-controlled customer/staff role with check constraint and customer default)
  and PostgreSQL customer sequence repair; `scripts.seed` also resyncs after
  explicit seeded IDs 1/2 so new customers get ID 3.
- Identity service `app/services/identity.py`: `resolve_identity` (new verified
  identity -> new customer; repeat -> same mapping; atomic duplicate handling
  without orphan customers), `provision_identity` (explicit link, refuses remap,
  optional staff grant/revoke), `set_staff_access`.
- Terminal-only CLI `scripts/provision_identity.py` with `link`, `grant-staff` and
  `revoke-staff`; Docker copies migration assets; Vercel preparation applies
  migrations only during explicit preparation, never cold starts/builds.
- Docs: [MIGRATIONS.md](../MIGRATIONS.md), [AUTH_SETUP.md](../AUTH_SETUP.md);
  architecture/Vercel notes updated for migrations.
- Key-free tests in `tests/test_identity_migrations.py` covering fresh/legacy PG
  upgrade data preservation, refusal of partial/damaged legacy schemas, unique
  identity/default role, provisioning/remap refusal, CLI, PG customer sequence and
  concurrent identity allocation/duplicate race.

## Decisions / interfaces for later parts

- `resolve_identity(issuer, subject, *, display_name=None, session=None) -> Identity`
  is the handoff point for later verified OIDC callbacks. It accepts no role input
  and always defaults new identities to `customer`.
- `Identity.role` is `IdentityRole` (`customer`/`staff`), server-controlled with a
  DB default/check. Later auth dependencies must enforce it server-side; the shared
  demo password is not a role.
- Existing customer API behavior, demo customer ID 1 selection and admin page are
  intentionally unchanged in part 1.
- Migration 0001 owns a frozen snapshot of the original schema; never edit it to
  import current model metadata. Future schema changes add new revisions.

## Validation (local run)

- SQLite: `uv run pytest -q` — 369 passed, 15 skipped (existing 8 PG-only skips +
  7 new PG-only migration/sequence tests).
- PostgreSQL isolated schemas:
  `QUICKBITE_TEST_DATABASE_URL=postgresql+psycopg://quickbite:quickbite@localhost:55432/quickbite uv run pytest -q`
  — 384 passed. No public demo data was reset.
- Ruff check/format and `docker compose config --quiet` run before commit.

## Not done / limitations

- No OIDC dependency/routes/session/CSRF/UI (parts 2–3); Authlib was not added.
  Part 2 will evaluate current Authlib primary docs (1.10, not old 1.5 examples)
  configured via env before adding the dependency.
- No cloud identity provider provisioning, real credentials or live provider calls.
- Role enforcement in APIs/SSE/admin lands with part 2; current demo password guard
  is unchanged. Downgrades are destructive and documented, not automatic.
