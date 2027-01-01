# Vercel Hobby handoff

The app has been deployed by the owner at
[QuickBite Support](https://quickbite-support-rosy.vercel.app/). This guide describes
the **Vercel Hobby** setup and repeatable preparation of its database. Git remains
disconnected until the entire reviewed stack, including auth backend, sign-in UI,
guided refunds and release-readiness fixes, is merged into `main`. Connecting Git
can trigger a deployment automatically. Intermediate stack revisions are not a
release: the auth backend alone cannot be used by the older browser client.
Follow [the release workflow](RELEASE_WORKFLOW.md) for all future changes.

## What runs where

```mermaid
flowchart LR
    Browser[Browser: OIDC sign-in and session] --> App[Vercel Python / FastAPI]
    App --> DB[(Managed Postgres + pgvector)]
    App --> Chat[Hosted chat API]
    App --> Embeddings[Hosted embedding API]
```

Vercel runs `app.main:app`, including the HTML, CSS, JavaScript, self-hosted fonts,
JSON API and SSE endpoint. There is no frontend build, Docker container, local
model, background service or writable local database on Vercel. `uv.lock` pins the
Python dependencies; `.python-version` selects Python 3.12.

`vercel.json` selects FastAPI and a 300-second function duration, within
[Hobby's limit with Fluid compute](https://vercel.com/docs/functions/limitations).
Use the Hobby plan and enable Fluid compute; no Pro features, cron or memory
overrides are configured. Vercel usage, external database quotas and hosted API
quotas are separate; this configuration does not make those services unlimited or
guarantee that API/database usage is free. Check the
[Hobby plan terms and limits](https://vercel.com/docs/plans/hobby) before publishing.

## 1. Supply a database and secrets

Create a dedicated managed PostgreSQL database with **pgvector**. For example,
[Neon supports pgvector](https://neon.com/docs/extensions/pgvector) and provides a
[pooled connection URL](https://neon.com/docs/connect/connection-pooling) suitable
for serverless apps. Pick a database region close to the Vercel function region.
Use the provider's TLS connection string, with `sslmode=require` or stricter.
Hosted connections reject missing, plaintext or ambiguous TLS modes.
The setup role must be able to create the vector extension and tables.

Use separate databases or provider branches for Preview and Production. Never
point a preview at data you need to preserve: this is a shared, mutable demo.

```sh
cp .env.vercel.example .env.vercel.local
uv sync --locked --group dev
```

Fill `.env.vercel.local` privately, then add the same settings to the appropriate
Vercel environment. The local file and `.vercel/` are git-ignored; `.vercelignore`
also excludes environment files from uploads. Keep values out of PRs and logs.

| Setting | Value |
|---|---|
| `DATABASE_URL` | Provider's pooled PostgreSQL URL with TLS; both `postgresql://` and `postgres://` are normalized to psycopg 3 |
| `LLM_BASE_URL` | `https://generativelanguage.googleapis.com/v1beta/openai`, or another OpenAI-compatible endpoint |
| `LLM_API_KEY` | Chat provider API key |
| `LLM_MODEL` | `gemini-2.5-flash`, or your provider's tool-calling model |
| `EMBEDDING_BASE_URL` | `https://generativelanguage.googleapis.com/v1beta` |
| `EMBEDDING_API_KEY` | Gemini API key with embedding access |
| `EMBEDDING_MODEL` | `gemini-embedding-001`; the app requests 384 dimensions |
| `PUBLIC_BASE_URL` | Production app origin using HTTPS, without a path |
| `OIDC_ISSUER` | Exact HTTPS provider issuer, preserving any trailing slash |
| `OIDC_CLIENT_ID` | Registered OIDC application client ID |
| `OIDC_CLIENT_SECRET` | OIDC application secret |
| `OIDC_SCOPES` | `openid profile email` (must include `openid`) |
| `VERCEL` | Set `1` in the local hosted-mode file; supplied automatically by Vercel |

The same Gemini key may fill both API-key settings. Set these explicit variables:
the Docker-only fallback from `GEMINI_API_KEY` does not apply on Vercel. Do not set
`POLICIES_DIR` to a Mac path; the bundled default points to `docs/policies/`.

Register `<PUBLIC_BASE_URL>/auth/callback` with the OIDC provider. Keep
`LOCAL_DEMO_MODE` unset on Vercel; hosted demo bypass fails closed. The old
`DEMO_ACCESS_PASSWORD` is ignored. See [AUTH_SETUP.md](AUTH_SETUP.md).

The public UI shell and assets load without a session. Customer APIs require
sign-in, scope data to the current customer, and require `X-CSRF-Token` on unsafe
requests. Admin pages/assets/APIs require an explicitly provisioned staff identity.
New identities receive new customer accounts without access to demo customer 1.
Real payments remain simulated.

## 2. Prepare the database once

Run against the intended deployment database **before deploying**:

```sh
uv run --env-file .env.vercel.local python -m scripts.prepare_vercel
uv run --env-file .env.vercel.local python -m scripts.prepare_vercel --check
```

Preparation applies versioned Alembic migrations (creating the extension/tables on
an empty database or adopting/upgrading a compatible legacy schema), seeds six
orders relative to now only when there are no customers, and indexes the 16 policy
sections. It preserves existing customers, orders, refunds, tickets, messages and
policy vectors. Unchanged embeddings are reused. An existing database missing any
of the six demo orders, their owner or item lines is rejected without reseeding.
Restore the missing rows or use a separate empty demo database; preparation never
repairs partial operational data by resetting it. A partial or incompatible legacy
schema is refused without stamping. Seed and index writes roll back together if
indexing fails; newly applied migrations may remain. `--check` verifies the code's
current Alembic head and required auth/proposal tables in the active schema, all
demo orders and ownership, policy content/model, and stored vectors. It makes no
model calls or data changes and needs no chat/embedding API keys. It requires
`VERCEL=1`, an explicit TLS database URL and valid OIDC configuration, including
client credentials. This checks configuration presence, not live provider/model
availability. Current code requires migration `0005_request_events`.

Builds and hosted cold starts never run migrations, create tables, seed data or call
embedding APIs. After changing policies, the embedding model or the schema, rerun
preparation for each environment before deploying that version. Owner claim and
staff provisioning use the terminal-only commands in
[AUTH_SETUP.md](AUTH_SETUP.md); see also [MIGRATIONS.md](MIGRATIONS.md).

Seed timestamps eventually age. To refresh demo cases, first confirm that clearing
the target database's operational history is intended, then run the existing
destructive reset explicitly and recheck:

```sh
uv run --env-file .env.vercel.local python -m scripts.seed
uv run --env-file .env.vercel.local python -m scripts.prepare_vercel --check
```

## 3. Review, configure and deploy

The deploying agent should:

1. Review the diff and run the checks below. Follow the project's reviewed-PR flow.
2. Import the repository into a **Hobby** Vercel project with the repository root
   as Root Directory and **FastAPI** as Framework Preset.
3. Keep the default install/build/output settings; do not set an output directory,
   Docker command, `uvicorn` start command or frontend build command. Keep Python
   3.12 and Fluid compute enabled. The entrypoint is `app/main.py` / `app.main:app`.
4. Add the environment settings above to Preview and Production with their
   respective database URLs. Finish preparation/checks for the intended database.
5. Merge the complete combined PR through review and passing CI while Git
   stays disconnected. After the final merge, record the final `main` SHA, rerun
   preparation from that revision, then connect Git with Production branch `main`.
   Only that complete reviewed revision may deploy to Production. Do not deploy a
   feature branch or an intermediate stack revision to Production. Optional
   previews use separate data and the same reviewed combined code.
6. Run the smoke checks below and record the deployed SHA and results. Do not
   upgrade the plan to resolve a misconfiguration.

```sh
uv run ruff check .
uv run ruff format --check .
uv run pytest -q
QUICKBITE_TEST_DATABASE_URL=postgresql+psycopg://quickbite:quickbite@localhost:55432/quickbite uv run pytest -q
node --test web/tests/*.test.mjs
docker compose config --quiet
```

The PostgreSQL command uses temporary schemas in the local Docker database. It
does not use or reset the managed deployment database. Unit tests use fake models
and ignore exported app keys. A real Vercel build and live hosted smoke test still
belong to the deploying agent; local tests cannot establish platform behavior.

## 4. Smoke checks and operation

- `/health` returns 200 when PostgreSQL is reachable; it does not certify schema,
  policy indexing or model availability. Use the preparation `--check` for data.
- `/` and public assets load signed out. `/api/orders` returns 401 without a
  session. Sign in through the configured provider and verify the account controls.
- A newly signed-in customer sees only their orders/history and receives 403 on
  admin routes. Explicitly provision staff and verify admin access. Sign out and
  verify the previous session no longer grants API access.
- Ask “Where's my order?” and a policy question. Markdown renders as readable text,
  the policy reply cites a source, and reloading preserves the conversation.
- Inspect POST `/api/chat/stream` in browser Network tools: it returns
  `text/event-stream`, progress/heartbeat frames, then one `result` after commit.
- In the disposable preview database, cancel order 1003 with a later confirmation;
  refresh orders and verify the state persists. Test a Rs 450 item refund on order
  1004 using the guided flow: preview/dismiss creates no refund, confirm creates
  one pending refund, and retry returns the same result. Review it as staff in
  `/admin`. Test stale/expired proposals and a handoff with disposable data.
  Do not mutate Production just to smoke-test it.
- Open **Your requests**, filter/load more and reload a request detail link.
  Anonymous tracking reads must return 401 and other-customer request IDs 404.
  Verify an existing request shows limited history and no invented review time.
  Use disposable data for creation/review/closure smoke tests; never add test
  requests to Production customer accounts.
- Stop/reload a request and verify history reconciliation. If a stream is interrupted
  near commit, inspect history/orders before retrying a mutation.

Hosted SQLAlchemy uses `NullPool` with the provider's connection pooler, a five-second
connect timeout and disabled automatic prepared statements. App transactions set
a 15-second statement timeout and five-second lock timeout. Chat HTTP operations
use 15-second timeouts without automatic retries; embedding HTTP operations use
ten-second timeouts and one attempt. These bound individual operations, not the
entire conversation. Slow/rate-limited providers return safe retryable errors.

SSE progress is tied to the active response, not a durable background job. Hobby's
300-second maximum also covers streamed responses. A platform termination can cut
off the final event even if a transaction committed; the existing browser history
reconciliation handles uncertain outcomes. Four streams are allowed **per function
instance**, not globally; provider/database quotas still constrain traffic.

For 503s, check OIDC configuration, the database URL, preparation result and provider
quotas without printing credentials. A 504 usually needs investigation of provider
latency, database locks or the function duration/Fluid compute setting. Re-run a
read-only check before retrying setup. Redeploy after changing Vercel environment
variables. To roll back code, use a previous Vercel deployment; code rollback does
not undo database mutations.

Configuration follows Vercel's [FastAPI integration](https://vercel.com/docs/frameworks/backend/fastapi)
and [Python runtime](https://vercel.com/docs/functions/runtimes/python). The local
Docker path keeps its startup/indexing behavior and container limits.

## Historical hosted-runtime validation

- PostgreSQL: **370 passed**, including all 41 deployment tests.
- SQLite: **362 passed, 8 PostgreSQL-only skips**.
- Web: **49 passed**.
- Ruff lint/format, locked dependencies, Compose configuration and Vercel schema
  fields/preset checks passed.
- `docker compose up --build -d --wait` succeeded; `/health`, `/`, `/admin` and
  `/api/orders` returned 200.
- No Vercel build/deployment, managed database preparation or new live-model eval
  was run. The deploying agent must validate those against the supplied services.


The counts above predate QB-001/QB-002. The current release record must report the
new final revision's tests and smoke results; these historical counts do not
certify the current deployment. This change does not provision a provider,
configure hosted secrets, prepare the managed database or deploy Production.
