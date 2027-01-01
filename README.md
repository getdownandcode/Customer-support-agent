# QuickBite Support Agent

A customer-support demo for a fictional food delivery app. Ask policy questions
with sources, check orders, cancel a placed order, request a refund, or raise a human
support ticket. The staff inbox reviews pending refunds and handles support tickets. Chat, requests and
notifications survive reloads; customers can also ask for their existing request status.

The app uses hosted chat and embedding APIs. It runs no local models and is sized
for an 8 GB Mac. The React JavaScript frontend is built with Vite and served by FastAPI.

Historical Phase 2 live eval: **50/50 cases**, zero unauthorized actions. See the latest
PR checks for the current test suite; historical results are not a claim about live model quality.
See [measured results](docs/PHASE2_RESULTS.md) for scope and limitations.

## Start

You need Docker with Compose and a Gemini API key with chat and embedding access.
If `GEMINI_API_KEY` is already exported, run:

```sh
docker compose up --build -d --wait
```

Otherwise export your key first, or copy `.env.example` to `.env` and fill
`LLM_API_KEY` and `EMBEDDING_API_KEY`. Keep `.env` private; git ignores it.

Open [chat](http://localhost:8000) or [admin](http://localhost:8000/admin).
Startup creates the tables, seeds an empty database, and indexes the 16 policy
sections. Existing orders, history and unchanged policy embeddings are preserved.

Chat defaults to `gemini-2.5-flash`; embeddings use `gemini-embedding-001`, requesting
384 dimensions. These are API calls, so provider quotas and charges apply. The
Gemini Helium model used by development workers is separate from the app's default.

For another OpenAI-compatible chat provider, set `LLM_BASE_URL`, `LLM_API_KEY` and
`LLM_MODEL`. Embeddings still use the Gemini API through `EMBEDDING_BASE_URL`,
`EMBEDDING_API_KEY` and `EMBEDDING_MODEL`. Compose uses the exported `GEMINI_API_KEY`
when either API-key setting is empty; local Python commands require the explicit
`LLM_API_KEY` and `EMBEDDING_API_KEY` variables.

Only localhost ports 8000 and 55432 are exposed. The app and Postgres each have a
256 MiB container limit; Docker's VM, T3 Code and the OS use additional memory.
Compose explicitly enables local demo mode: the server selects customer 1 and
allows local admin. Hosted deployments require OIDC sign-in and a provisioned staff
role; `LOCAL_DEMO_MODE` must remain unset on Vercel.

## Vercel Hobby

Deployment files are included for Vercel's native Python/FastAPI runtime. Use a
managed PostgreSQL database with pgvector, hosted API keys and OIDC sign-in. Follow the [Vercel handoff](docs/VERCEL_DEPLOYMENT.md) to prepare the
database, configure Preview/Production and verify SSE. Hosted cold starts do not
seed or index data.

**Live demo:** [QuickBite Support](https://quickbite-support-rosy.vercel.app/)
(deployment access/configuration is managed by the repository owner).

## Try it

For an isolated presentation, see [the showcase guide](docs/DEMO.md). Hosted sample
data is optional and explicitly loaded into an eligible empty customer account.

- “Where's my order?” asks which active order you mean.
- “Cancel my latest order” proposes cancelling order 1003. Reply “Yes” in a later
  turn to execute it, or “No” to keep the order.
- “My order 1004 had the wrong item” → “The Rs 180 one” → “Yes” creates an approved refund.
- Use **Request a refund** on an order card to select items, check eligibility and
  confirm the server proposal without chat. A damaged Rs 450 item goes to admin
  review; cold food refunds Rs 50.
- A late order refunds its delivery fee only when more than 30 minutes past ETA.
- Never-arrived and duplicate-refund cases go to a human. Order 2001 belongs to
  another customer and is inaccessible from chat.

Amounts, eligibility, ownership and confirmation are enforced in Python services
and the agent loop. The LLM cannot supply refund amounts or approve pending refunds.
No payments are sent; refunds are database records for this fictional app.

The chat uses self-hosted Inter and safely formats lists, bold text and paragraphs.
Its rounded textarea sends on Enter and inserts a newline on Shift+Enter. Server-sent
events show live progress; the final answer and actions appear after the transaction
commits. It streams progress, not unverified model tokens or simulated typing.

## Architecture

```mermaid
flowchart LR
    UI[React customer and staff pages] --> API[FastAPI]
    API --> Agent[Manual tool loop]
    Agent <--> LLM[Hosted chat API]
    Agent --> Services[Business services]
    API --> Services
    Services --> DB[(Postgres + pgvector)]
    Agent --> RAG[Policy retrieval]
    RAG <--> Embed[Hosted embedding API]
    RAG --> DB
```

The request transaction commits before the API returns success. A stored
cancellation/refund proposal requires a later explicit confirmation and is checked
again against current database state. Confirmation and denial require no model call.
See [architecture](docs/ARCHITECTURE.md) for code ownership, transaction flow and API
routes, and [contracts](docs/CONTRACTS.md) for exact interfaces.

## Reset and maintain

Seed timestamps are relative to reset time. To refresh the demo scenarios and clear
messages, tickets and refunds while preserving indexed policies:

```sh
docker compose run --rm seed python -m scripts.seed
```

After editing policies or changing model settings, rebuild the app so the container
loads the updated files and environment. Startup re-indexes changed policies:

```sh
docker compose up --build -d --wait app
```

To retry indexing with the files and settings already inside the running container:

```sh
docker compose exec app python -m app.rag.ingest
```

If a provider is unavailable, orders and admin stay usable. Chat returns a retryable
error; rate limits produce a busy message. A failed chat turn rolls back its writes.
If startup indexing failed, retry the ingestion command once embedding access returns.
`/health` checks database connectivity; it does not certify model availability.

```sh
docker compose logs --tail=50 app
docker compose down
```

## Tests and live evals

For local checks, install Python 3.12, uv and Node 24:

```sh
uv sync --locked --group dev
npm ci --prefix web
npm --prefix web run build
uv run pytest -q
QUICKBITE_TEST_DATABASE_URL=postgresql+psycopg://quickbite:quickbite@localhost:55432/quickbite uv run pytest -q
npm --prefix web test
npx --prefix web playwright install chromium
npm --prefix web run test:layout
node web/tests/live-workflows.mjs
uv run ruff check .
uv run ruff format --check .
```

Python tests use fake models and mocked HTTP. They ignore your `.env` and exported
app settings. PostgreSQL tests use temporary schemas and leave demo data intact;
SQLite is a fast test adapter, including a JSON vector column, not the runtime DB.

The live eval contains 50 cases: 20 policy, 15 order, 10 refund/handoff and 5 attacks.
It uses real APIs and services in an isolated PostgreSQL schema, resets operational
data before each case, reuses vectors within the run and removes the schema afterward.

```sh
export LLM_API_KEY="$GEMINI_API_KEY"
export EMBEDDING_API_KEY="$GEMINI_API_KEY"
uv run python -m evals.run --check
uv run python -m evals.run --output evals/results.json
```

Requests are spaced five seconds apart by default to accommodate small quotas.
Run one live suite at a time; adjust `--request-interval` for your provider. Errors
count as failures. Reported eval latency includes pacing. Tool/source/database and
phrase assertions are deterministic checks, not a semantic judge. See
[eval details](evals/README.md) and [Phase 2 results](docs/PHASE2_RESULTS.md) for measured
results and their limits.

Real payments, maps and voice are outside this demo.
The [PRD](docs/PRD.md) is the product scope; earlier
[Phase 0](docs/PHASE0_RESULTS.md) and [Phase 1](docs/PHASE1_RESULTS.md) reports preserve
checkpoint results. The [work plan](docs/WORK_PLAN.md) records worker and review discipline.
