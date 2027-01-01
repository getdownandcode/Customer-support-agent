# QuickBite deployment runbook

## Existing targets only

Use Vercel project **quickbite-support**, team **getdownandcodes-projects**,
project ID `prj_YI8vRwnWNLS71vkZaKP4feTYKPEa`, on Hobby, and these connected
Neon Free resources:

| Environment | Resource | Store ID |
|---|---|---|
| Preview | quickbite-postgres-preview | store_ZWea1SdZMS5OSnqd |
| Production | quickbite-postgres-prod | store_LJ7QOi03xeUx1FWt |

Production Neon project: `empty-snow-66275098`.
Live site: https://quickbite-support-rosy.vercel.app/
Git is connected; Production branch is **main**. Feature branches cannot deploy
to Production. Keep separate environment mappings and existing auth/security.

Do not provision a database, reconnect integrations, reset/seed deployed data,
rotate passwords, downgrade or export secrets as part of a release. Production
and Preview Secrets being unreadable is expected. Do not ask the owner to retrieve
connection strings or copy secrets to chat/local files when Query is available.
All models remain hosted APIs; do not add local models or services. Preserve the
existing small app/database limits and do not change Docker VM or system memory.

## Authorized SQL route

Use **Vercel dashboard > quickbite-support > Storage > existing Neon resource >
Database > Query**. This built-in editor uses the authenticated Vercel session;
no separate Neon SSO or database password is required. Existing Agent Tools may
also be used if they expose authorized SQL execution without new permissions/keys.

- [Preview resource](https://vercel.com/getdownandcodes-projects/quickbite-support/integrations/neon/icfg_RB5olG7svdkfqLAF8UfV7nf1/resources/storage/store_ZWea1SdZMS5OSnqd/guides): choose Query.
- [Production Query](https://vercel.com/getdownandcodes-projects/quickbite-support/integrations/neon/icfg_RB5olG7svdkfqLAF8UfV7nf1/resources/storage/store_LJ7QOi03xeUx1FWt/query).

Confirm resource name, store ID, database and active schema before running SQL.
A browser redirected to login is not an authenticated SQL route. If the plugin
cannot execute SQL and no authenticated browser is available, provide Dot with
exact reviewed SQL, preflight/postflight queries and resource links. Do not request
secrets or replace the database. Report this specific access limitation.

## Explicit migrations before release

1. Derive PostgreSQL DDL from the selected frozen Alembic revision. Review columns,
   defaults, foreign keys, constraints, indexes and exact revision transition.
2. Prepare one guarded transaction that refuses the wrong schema/revision or any
   partial prior state. Lock the revision row/table and update exactly one expected
   version row. Include no backfill, seed/reset, destructive repair or downgrade.
3. Apply to confirmed **Preview first**. Capture read-only preflight and postflight
   structure/revision/count evidence, then smoke-test only disposable Preview data.
4. Only after Preview passes, apply identical reviewed additive SQL to confirmed
   **Production**. Verify structure/revision and reconcile observed counts read-only, accounting
   for concurrent application writes as described in the release handoff. Never
   perform test customer mutations on Production.
5. No merge until both database revisions are confirmed. A passing build or
   `/health` response cannot substitute for migration/schema verification.

For QB-003 the exact release packet is
[QB003_QUERY_HANDOFF.md](deployment/QB003_QUERY_HANDOFF.md), with guarded
`0004_refund_proposals` → `0005_request_events` SQL and validation queries.
Existing history is not backfilled; legacy requests explicitly show limited history.

Builds and hosted cold starts never migrate, seed, create tables or index policies.
The Query execution is a separate authorized migration before release. Local
Compose setup and isolated tests may use their existing migration/seed paths;
those commands are not a hosted release procedure.

## Review, merge and deployment

- Keep one focused PR for one ticket. Review every diff/commit, fix introduced
  findings, and pass required **test** and **web** CI on the final up-to-date head.
  Keep schema/runbook changes in the same reviewed PR. Follow
  [RELEASE_WORKFLOW.md](RELEASE_WORKFLOW.md); do not push features directly to main.
- After both DBs are confirmed ready, merge using the owner's explicit approval.
  Record the exact merged SHA. Vercel should deploy main automatically.
- Inspect the deployment ID, source SHA and target. If automation does not deploy,
  deploy that same reviewed merged SHA to this existing project, never a feature
  branch or an unreviewed local tree. Do not change resource mappings or plan.
- Verify Ready and the Production alias, then `/health`, shell/assets, signed-out
  customer API 401 and staff authorization boundaries. Check owned requests and
  cross-customer isolation using an already-authorized session if available; report
  live checks skipped for lack of a session. No disabling auth or Production test
  mutations. Read-only tracking requests also need their bootstrapped session token.
- Report **migration evidence**, **merged SHA**, and **deployment evidence**
  separately, including checks passed/skipped and any blocker. Never equate a
  successful build with database readiness.

## Runtime and local checks

FastAPI (`app.main:app`), plain JS/assets and SSE run on Vercel. Managed
PostgreSQL/pgvector stores data; hosted APIs supply chat/embeddings. Dependencies
are pinned in `uv.lock`; Python is 3.12. `vercel.json` configures main-only Git
Production deployment and a 300-second function duration. No frontend build,
model container, separate queue or background service is needed.

Hosted SQLAlchemy uses NullPool with the provider pooler, TLS, five-second connect
and lock limits and a 15-second statement timeout. Hosted cold starts do no setup.
`/health` tests connectivity only, not schema, embeddings or provider readiness.
SSE emits committed results; interrupted clients reconcile persisted history.

```sh
uv run ruff check .
uv run ruff format --check .
npm ci --prefix web
npm --prefix web run build
uv run pytest -q
QUICKBITE_TEST_DATABASE_URL=postgresql+psycopg://quickbite:quickbite@localhost:55432/quickbite uv run pytest -q
node --test web/tests/*.test.mjs
docker compose config --quiet
```

These use fake providers and local isolated schemas, never the hosted databases.
See [AUTH_SETUP.md](AUTH_SETUP.md) for existing identity/security contracts and
[MIGRATIONS.md](MIGRATIONS.md) for versioned migration implementation details.
