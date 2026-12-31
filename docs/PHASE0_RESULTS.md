# Phase 0 checkpoint

Phase 0 is complete. The main orchestrator reviewed the supplied brief, runtime/model
changes and the interface/test changes before committing. Phase 1 workers have not
started; this is the requested pause between phases.

## Built

- Python 3.12 environment with a checked lockfile and no local model dependencies.
- FastAPI health endpoint, environment configuration and secret-valued API settings.
- All database tables, integer-rupee fields, UTC timestamps, status constraints,
  foreign keys and a unique refund-per-order constraint.
- PostgreSQL `vector(384)` policy storage with embedding model metadata.
- Six relative-time seed scenarios and an explicit operational data reset command.
  Default Compose startup seeds only an empty database and preserves existing data.
- Pydantic API schemas, service/RAG/agent stubs and documented shared contracts.
- An isolated worker plan with requested Gemini/OpenCode models and orchestrator PR
  review/merge ownership. Future feature work requires PRs and preserves commit history.
- CI runs lint, formatting and the test suite on both SQLite and PostgreSQL/pgvector.

## Validation

| Check | Observed result |
|---|---|
| Key-free pytest, SQLite | 20 passed, no warnings |
| Key-free pytest, actual PostgreSQL/pgvector | 20 passed, no warnings |
| Ruff lint | Passed |
| Ruff formatting | 36 Python files passed |
| Dependency lock check | Passed |
| Compose configuration | Passed |
| Clean `docker compose up --build -d --wait` | App and database healthy; seed exited 0 |
| `/health` in running container | HTTP 200, status ok |
| PostgreSQL schema/data smoke check | vector extension, vector(384), model metadata, 2 customers, 6 orders |
| Non-destructive seed CLI | Preserved an inserted smoke message |
| Reset seed CLI | Removed smoke message and restored 6 fresh orders |
| Local model library check inside image | No torch, sentence_transformers, transformers or NumPy |
| Exported-key scan of staged runtime files | No exported API keys found |

Postgres tests use a fresh temporary schema per test and remove it afterward; they
do not reset the demo's public schema. Both test runs remove `LLM_API_KEY` and
`EMBEDDING_API_KEY` from the process environment and do not make model API calls.

## Resource scope

The user's 8 GB Mac constraint supersedes the original local BGE requirement. Both
chat and embeddings use hosted APIs. Gemini `gemini-embedding-001` is the planned
embedding default, requesting 384 dimensions. Its adapter is a Phase 1 task.

Steady-state containers used approximately 128 MiB combined in a foundation idle
snapshot (app about 66 MiB, database about 62 MiB). Each container has a 256 MiB
limit. These observations exclude Docker's VM, T3 Code, worker processes and the OS;
the final integrated application will need another measurement.

The database uses localhost port 55432 because an existing local PostgreSQL service
owns port 5432. The app uses localhost port 8000. System and Docker VM settings were
not changed.

## Deferred to their planned phases

Business rule implementation, policy ingestion/search, the manual LLM tool loop,
confirmation enforcement and web pages belong to Phase 1. HTTP feature endpoints,
end-to-end sample runs, 50 real-model evals and final README/results belong to Phase 2.
No live model quality or eval pass rate is claimed at this checkpoint.
