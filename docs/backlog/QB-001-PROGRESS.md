# QB-001 progress — part 1

Status: **QB-001 is not complete.** Part 1 is in [PR #17](https://github.com/getdownandcode/Customer-support-agent/pull/17);
all Gemini review findings have been addressed and are ready for parent re-review.
Parts 2 and 3 remain planned; no login routes/UI, session enforcement or deployment
auth changes are enabled yet.

## Review fixes addressed in part 1

- `migrations/env.py` reuses `app.db.create_app_engine(force_null_pool=True)` when
  no connection is injected, so direct Alembic CLI runs enforce hosted TLS,
  `connect_timeout=5`, `prepare_threshold=None` and `NullPool` identically to
  `init_db`/setup without disturbing injected test connections.
- `migrations/versions/0001_initial_schema.py` resolves `schema_translate_map` or
  PostgreSQL `current_schema()`, validates full FK column tuples, referred schema
  and FK options, validates exact unique constraint/index tuples (rejecting
  unexpected unique/partial/expression/include indexes), validates exact known
  check constraint names and narrow canonicalized expressions (plus PostgreSQL
  `convalidated`), and refuses incompatible schemas without stamping.
- `migrations/versions/0002_identity_sequence.py` and `scripts/seed.py` each keep
  a self-contained `_sync_customer_sequence` helper (historical migration stays
  independent of runtime code) that acquires `LOCK TABLE customers IN SHARE ROW
  EXCLUSIVE MODE`, refuses missing owned sequences, inspects `last_value`/`is_called`
  and `MAX(id)`, and advances forward only (never rewinding an ahead sequence).
- NUL byte validation in identity claims/display names and DDL-free provisioning CLI
  from `db63b4a` are preserved.
- Legacy adoption tests now use an independent frozen raw-SQL pre-Alembic schema
  snapshot derived from `674bb52:app/models.py` (no runtime `git show` or migration
  round-trip) and cover all incompatible mismatch repros, cross-schema FKs, CLI
  TLS enforcement, forward-only sequence sync and concurrent insert blocking.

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

- SQLite: `uv run pytest -q` — 376 passed, 33 skipped (existing 8 PG-only skips +
  25 PG-only migration/sequence/CLI tests).
- PostgreSQL isolated schemas:
  `QUICKBITE_TEST_DATABASE_URL=postgresql+psycopg://quickbite:quickbite@localhost:55432/quickbite uv run pytest -q`
  — 409 passed. No public demo data was reset.
- `uv run ruff check .` and `uv run ruff format --check .` passed (79 files formatted).
- Not re-run in this review-fix pass: web mock checks and `docker compose config`
  (no web/Docker files changed).

## Not done / limitations

- No OIDC dependency/routes/session/CSRF/UI (parts 2–3); Authlib was not added.
  Part 2 will evaluate current Authlib primary docs (1.10, not old 1.5 examples)
  configured via env before adding the dependency.
- No cloud identity provider provisioning, real credentials or live provider calls.
- Role enforcement in APIs/SSE/admin lands with part 2; current demo password guard
  is unchanged. Downgrades are destructive and documented, not automatic.
