# Rules for coding agents

## Read first
docs/PRD.md, docs/ARCHITECTURE.md, docs/TASKS.md

For future features, also read docs/backlog/README.md and the selected ticket.

## Stack
Python 3.12, FastAPI, SQLAlchemy 2, Postgres with pgvector, hosted embedding APIs, React (JavaScript) + Vite, pytest, Docker Compose.

## Hardware constraint (user update)
- Target an 8 GB Mac; use cloud workers for large test or review jobs.
- All chat and embedding models run through hosted APIs. No local model downloads,
  sentence-transformers, PyTorch, Ollama or model-serving containers.
- Keep app and database containers small; do not change system or Docker VM memory settings.

## Rules
- No agent framework. Write the tool-calling loop yourself.
- Business rules live in `app/services/`. The LLM never decides eligibility or amounts.
- Every order lookup is scoped to the current customer.
- Read LLM_BASE_URL, LLM_API_KEY and LLM_MODEL from env (OpenAI-compatible API). Never commit keys.
- Tests use a fake LLM, so they run without a key.
- Only edit the files your task owns. If an interface must change, report it instead of changing it.
- Money is stored as integer rupees. Times are stored in UTC.
- All new features go through a focused PR. Review every commit/diff and pass
  relevant tests and CI before merging to main; no direct feature pushes to main.
- Production Vercel deployment follows a reviewed merge to main. Do not deploy
  feature branches to Production or deploy unreviewed local changes.

## Done means
Tests pass, `docker compose up` works, and you report what you built and what you skipped.
