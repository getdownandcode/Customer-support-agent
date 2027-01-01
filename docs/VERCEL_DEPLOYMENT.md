# Vercel Hobby handoff

The app has been deployed by the owner at
[QuickBite Support](https://quickbite-support-rosy.vercel.app/). This guide describes
the **Vercel Hobby** setup and repeatable preparation of its database. Git remains
disconnected until the deployment setup and release workflow are reviewed and
merged into `main`; connecting Git can trigger a deployment automatically.
Follow [the release workflow](RELEASE_WORKFLOW.md) for all future changes.

## What runs where

```mermaid
flowchart LR
    Browser[Browser: shared demo password] --> App[Vercel Python / FastAPI]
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
| `DEMO_ACCESS_PASSWORD` | Random password, at least 16 characters; HTTP Basic username is `quickbite` |
| `VERCEL` | Set `1` in the local hosted-mode file; supplied automatically by Vercel |

The same Gemini key may fill both API-key settings. Set these explicit variables:
the Docker-only fallback from `GEMINI_API_KEY` does not apply on Vercel. Do not set
`POLICIES_DIR` to a Mac path; the bundled default points to `docs/policies/`.

All pages, assets and API routes require the shared password in hosted mode, except
`/health`. Missing or short passwords fail closed with 503. The browser's password
prompt covers same-origin API and SSE requests. Static CDN promotion is disabled in
`pyproject.toml` so `/admin.html` and other assets cannot bypass this guard.

This is a password for the whole demo, including admin, not separate customer/admin
accounts. Share it only with trusted reviewers; everyone uses customer 1 and can
review simulated refunds. Real payments and public customer authentication remain
outside this demo's scope.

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
indexing fails; newly applied migrations may remain. `--check` verifies all demo
orders and their ownership, compares policy content/model and validates stored
vectors; it makes no model calls or data changes and needs no API keys or demo
password. It still requires `VERCEL=1` and an explicit TLS database URL. It cannot
certify model availability.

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
5. Deploy a preview, perform the smoke checks below, then deploy Production when
   satisfied. Use the dashboard or Vercel CLI in the intended account. Do not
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
- `/`, `/admin`, `/admin.html`, assets and `/api/orders` challenge unauthenticated
  requests with 401. With `quickbite` and the shared password, pages and fonts load.
- Ask “Where's my order?” and a policy question. Markdown renders as readable text,
  the policy reply cites a source, and reloading preserves the conversation.
- Inspect POST `/api/chat/stream` in browser Network tools: it returns
  `text/event-stream`, progress/heartbeat frames, then one `result` after commit.
- In the disposable preview database, cancel order 1003 with a later confirmation;
  refresh orders and verify the state persists. Test a Rs 450 item refund on order
  1004 and review it in `/admin`. Do not mutate Production just to smoke-test it.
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

For 503s, check the password length, database URL, preparation result and provider
quotas without printing credentials. A 504 usually needs investigation of provider
latency, database locks or the function duration/Fluid compute setting. Re-run a
read-only check before retrying setup. Redeploy after changing Vercel environment
variables. To roll back code, use a previous Vercel deployment; code rollback does
not undo database mutations.

Configuration follows Vercel's [FastAPI integration](https://vercel.com/docs/frameworks/backend/fastapi)
and [Python runtime](https://vercel.com/docs/functions/runtimes/python). The local
Docker path keeps its startup/indexing behavior and container limits.

## Local validation for this handoff

- PostgreSQL: **370 passed**, including all 41 deployment tests.
- SQLite: **362 passed, 8 PostgreSQL-only skips**.
- Web: **49 passed**.
- Ruff lint/format, locked dependencies, Compose configuration and Vercel schema
  fields/preset checks passed.
- `docker compose up --build -d --wait` succeeded; `/health`, `/`, `/admin` and
  `/api/orders` returned 200.
- No Vercel build/deployment, managed database preparation or new live-model eval
  was run. The deploying agent must validate those against the supplied services.
