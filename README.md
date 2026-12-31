# QuickBite Support Agent

AI customer support for a made-up food delivery app. It answers policy questions with sources, checks and cancels orders, handles refunds and passes risky cases to a human.

## How to build it
1. Open this folder in T3 Code.
2. Give the agent this prompt:

> Read AGENTS.md and everything in docs/. Follow docs/TASKS.md. Do Phase 0 yourself and commit. Then run Phase 1 with one subagent per task. Then do Phase 2 yourself. Stop after each phase and show me test results.

If your agent can't run subagents, run each Phase 1 task in its own thread on its own git worktree.

## You need
Docker, and an API key for an LLM that supports tool calling.

## Current checkpoint: Phase 1

The four worker PRs are reviewed and merged: business services, hosted policy
retrieval, the confirmation-enforced agent, and the chat/admin UI. Validation:
**275 Python tests pass on PostgreSQL**, **269 pass on SQLite** (six Postgres-only
skips), and **23 web mock/controller tests pass**.

The HTTP feature endpoints and static-page routing are still Phase 2 work. The
running server currently exposes the foundation health endpoint. Live-model use-case
checks, the 50-case eval, and the final code/documentation review remain for Phase 2.
See [Phase 1 results](docs/PHASE1_RESULTS.md) and the earlier
[foundation report](docs/PHASE0_RESULTS.md).

Start the foundation:

```sh
cp .env.example .env
docker compose up --build -d --wait
curl http://localhost:8000/health
```

All chat and embedding models run on hosted APIs. There are no model downloads or
local model servers. Compose limits the app and Postgres to 256 MiB each (Docker's
VM and T3 Code use additional memory).

No API key is needed for Phase 0 or unit tests. For the completed agent, set
`LLM_BASE_URL`, `LLM_API_KEY` and `LLM_MODEL` in your environment or local `.env`.
Use an OpenAI-compatible provider and a model that supports tool calling. For Gemini
chat, use `https://generativelanguage.googleapis.com/v1beta/openai` as the base URL.
Export `LLM_API_KEY="$GEMINI_API_KEY"` to use your already-exported key without writing
it to a file. The app reads only the configured `LLM_*` variables for chat.

Hosted embeddings use `EMBEDDING_BASE_URL`, `EMBEDDING_API_KEY` and `EMBEDDING_MODEL`.
The default is Gemini `gemini-embedding-001` with 384-dimensional vectors. Compose maps
an already-exported `GEMINI_API_KEY` to `EMBEDDING_API_KEY` if the latter is unset;
local Python commands require `export EMBEDDING_API_KEY="$GEMINI_API_KEY"`.

Compose seeds an empty database without overwriting existing history. To reset demo
orders relative to the current time and clear refunds, tickets and messages:

```sh
docker compose run --rm seed python -m scripts.seed
```

Policy chunks are preserved by the operational data reset. Policy ingestion is
implemented and will be connected during Phase 2. Postgres and HTTP ports bind to localhost only.

Local checks (Python 3.12 and uv):

```sh
uv sync --locked --group dev
uv run pytest -q
uv run ruff check .
uv run ruff format --check .
docker compose config --quiet
node --test web/tests/*.test.mjs
```

Python tests use SQLite with foreign keys enabled and a JSON vector adapter; actual
deployment uses PostgreSQL and `vector(384)`. Agent and retrieval tests inject fake
models; web tests need Node 18+ and no package installation. CI uses Node 24.
The original local BGE requirement was replaced by hosted embeddings for the user's
8 GB Mac. See [Gemini embeddings](https://ai.google.dev/gemini-api/docs/embeddings).

Run the same tests against the running PostgreSQL container with isolated temporary
schemas (the seeded demo data is left intact):

```sh
QUICKBITE_TEST_DATABASE_URL=postgresql+psycopg://quickbite:quickbite@localhost:55432/quickbite uv run pytest -q
```

See [shared contracts](docs/CONTRACTS.md) and the
[worker and PR review plan](docs/WORK_PLAN.md) before starting parallel work.
