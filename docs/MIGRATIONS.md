# Database migrations

QuickBite uses Alembic 1.x (locked in `uv.lock`) with explicit, frozen schema
revisions under `migrations/versions/`. Historical revisions never import the
mutable application model metadata or use autogenerate.

## Files and entrypoints

- `alembic.ini` points at `migrations/` for direct CLI use.
- `migrations/env.py` uses an injected `config.attributes["connection"]` when
  present, otherwise creates an engine through `app.db.create_app_engine(force_null_pool=True)`
  so direct Alembic CLI runs enforce the same hosted TLS, `connect_timeout=5`,
  `prepare_threshold=None` and `NullPool` policy as `init_db`/setup. Isolated
  schema tests pass an engine/connection with `schema_translate_map` or `search_path`.
- `app.db.upgrade_database(target=None)` / `app.db.init_db(engine=None)` are the
  programmatic migration entrypoints for an engine or injected connection.
- Local Docker copies `alembic.ini` and `migrations/` into the app image. Local
  startup and `scripts.seed` apply migrations before using the database.
- Hosted builds and cold starts never migrate. Existing-project releases use the
  reviewed SQL in the authenticated Vercel Query editor, Preview then Production.
  See [VERCEL_DEPLOYMENT.md](VERCEL_DEPLOYMENT.md). `scripts.prepare_vercel` is a
  historical initial-setup utility that can seed/index; do not use it for these
  existing hosted resources.

```sh
# Local isolated development database only; not a hosted release procedure
uv run alembic current
uv run alembic upgrade head

```

## Fresh and legacy databases

`0001_initial_schema` creates the original `customers`, `orders`, `order_items`,
`refunds`, `tickets`, `messages` and `doc_chunks` schema (including the pgvector
extension/column) on an empty database. If the pre-Alembic tables already exist,
it resolves the active schema (`schema_translate_map` or PostgreSQL
`current_schema()`), validates the full baseline (tables, columns, types,
nullability, primary keys, full foreign-key tuples/referred schema/options, unique
constraints, validated known check expressions, and indexes including unexpected
unique/partial/expression indexes) and adopts it without recreating or resetting
data. A partial or incompatible legacy schema raises an error and is not stamped
when the caller rolls back the failed migration transaction. Stamping an
incompatible schema requires an explicit human decision outside these migrations.

`0002_identity_sequence` adds `identities` and repairs the PostgreSQL
`customers.id` sequence under a `SHARE ROW EXCLUSIVE` table lock, reading
`MAX(id)` and sequence `last_value`/`is_called` and advancing forward only (never
rewinding an ahead sequence, advancing an uncalled sequence that would collide,
and refusing missing owned sequences). Explicit seeded IDs 1/2 therefore allocate
the next new customer as ID 3 instead of colliding; `scripts.seed` keeps its own
runtime copy of the same locked, forward-only, missing-sequence-refusing sync so
historical migrations stay independent of runtime helpers.

Upgrades preserve existing customers, orders, order items, refunds, tickets,
messages and policy vectors. Re-running migrations is idempotent. The destructive
local `scripts.seed` reset still deletes operational data and now also clears
`identities` before deleting customers, so it is not an upgrade path.

Rollback notes: `downgrade 0001` drops baseline tables and their data;
`downgrade 0002` drops the `identities` table. Back up before any downgrade; the
application does not run downgrades automatically.

## Identity mapping and provisioning

`identities` has a unique `(issuer, subject)` pair, a foreign key to `customers`,
and a server-controlled `role` (`customer` default or `staff`, check-constrained).
It is not mapped to customer 1 automatically and never derives staff from
browser/provider role claims.

- `app.services.identity.resolve_identity(issuer, subject, display_name=None, session=None)`
  is the interface for later verified OIDC routes: existing mappings resolve
  unchanged; a first verified login gets a new customer and the `customer` role.
  Concurrent duplicate inserts roll back their savepoint so no orphan customer
  remains.
- `provision_identity(issuer, subject, customer_id=..., staff=None, session=None)`
  explicitly links an identity to an existing customer (including demo customer 1)
  and grants/revokes staff only when asked. Linking to a different customer is
  refused.
- `set_staff_access(issuer, subject, staff=..., session=None)` grants/revokes staff
  on an already-provisioned identity and refuses unknown identities.

Terminal-only provisioning CLI (no HTTP route). Run explicit database setup first;
role changes never apply pending migrations, including emergency staff revocation:

```sh
uv run python -m scripts.provision_identity link \
  --issuer https://issuer.example --subject owner-sub --customer-id 1 --staff
uv run python -m scripts.provision_identity grant-staff \
  --issuer https://issuer.example --subject staff-sub
uv run python -m scripts.provision_identity revoke-staff \
  --issuer https://issuer.example --subject staff-sub
```

For Docker: `docker compose exec app python -m scripts.provision_identity ...`.
For hosted setup: `uv run --env-file .env.vercel.local python -m scripts.provision_identity ...`.
Never share the shared demo password as a role; roles are enforced by the later
auth layer.


## QB-003 request events

`0005_request_events` adds one event table and its refund/ticket indexes. It does
not alter, reseed or backfill existing requests. Use the guarded
[QB-003 Query handoff](deployment/QB003_QUERY_HANDOFF.md), Preview first and then
Production, before merging. Do not run hosted preparation, seed/index, reset or
downgrade on either existing resource; hosted cold starts perform no setup. Ticket 2 code can run against this additive schema, but
writes from that older code cannot acquire tracking history retroactively.

A representative SQLite and PostgreSQL test upgrades an existing 0004 database,
checks legacy requests and their limited history, records a review, downgrades to
0004 and checks the review's current status and existing ticket survive. Downgrade
drops only events in these isolated test cases. This is not authorization to
downgrade either hosted resource. The app never automatically downgrades or
resets deployed data.
