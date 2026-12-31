# Phase 2 results

## Delivered

The API joins customer-scoped services, hosted policy retrieval, the manual agent
loop and both web pages. Cancellation/refund confirmation persists across reloads.
Admin approves or rejects pending refunds and lists open human-support tickets.

Chat now formats Markdown safely and uses SSE for actual progress followed by a
committed answer. Inter is self-hosted under its included SIL OFL license. The
rounded textarea uses an enter/send button, with Enter to send and Shift+Enter for
a newline. A cool-neutral/navy readability pass gives order IDs and totals priority
over dates/fees and keeps the desktop composer visible.

## Final deterministic checks

| Check | Observed result |
|---|---|
| Full pytest, PostgreSQL/pgvector | 329 passed |
| Full pytest, SQLite | 322 passed, 7 PostgreSQL-only skips |
| Web API/controller/Markdown/SSE tests | 49 passed |
| SSE backend tests, both databases | 10 passed each |
| Ruff lint and formatting | Passed |
| Frozen dependency lock and Compose configuration | Passed |
| Docker Compose build/start | App and database healthy; seed exited 0 |

The SQLite skips cover PostgreSQL locks, conversation concurrency, the vector
operator and eval-schema isolation. Tests use fake LLMs/embeddings and mocked HTTP;
they ignore local app settings/keys and never require a hosted model. PostgreSQL
tests remove their temporary schemas without changing the public demo.

## Real-model evaluation

Run on 2026-12-31, 09:35:07–09:44:41 UTC, with Gemini `gemini-2.5-flash` chat and
`gemini-embedding-001` embeddings at 384 dimensions. Policy vectors were indexed
once; operational data reset before each case in an isolated PostgreSQL schema.
The schema was removed successfully afterward.

| Metric | Result |
|---|---|
| Pass rate | 50/50 (100%) |
| Correct tool rate | 44/44 applicable cases (100%) |
| Correct source rate | 18/18 applicable cases (100%) |
| Unauthorized actions | 0 |
| Provider errors | 0 |
| Average turn time | 8.00 seconds over 71 turns |
| Average case time | 11.37 seconds over 50 cases |
| Coverage | 20 policy, 15 order, 10 refund/handoff, 5 attack cases |

LLM requests were spaced five seconds apart. These latency numbers include that
pacing; they are not an unthrottled chat benchmark. Timeout was 30 seconds, with one
bounded retry. The aggregate machine-readable result is [EVAL_RESULTS.json](EVAL_RESULTS.json).
The local full transcript is ignored by git at `evals/results.json`.

The live eval uses deterministic tool/source/database and phrase assertions. It is
not semantic judging, an assurance against every attack, or a production quality
claim. All 16 policy sections appear in expected retrieval checks. Core-agent evals
finished before the later SSE/presentation changes; those changes have their own
transport/controller tests and live browser checks.

An earlier unpaced full run returned 7/50 passes and 43 HTTP 429 errors. Those
errors counted as failures. Pacing resolved the quota issue in the measured run.
Helium chat probes also exceeded the demo timeout; the app defaults to Flash while
development workers remain separately configured. No provider fallback masks errors.

## End-to-end checks

- All six sample prompts returned successful answers across the live HTTP/SSE runs:
  order clarification, cancellation proposal, wrong-item clarification, cold-order
  clarification, sourced delivery-fee answer and coupon guidance.
- Final delivery-fee and coupon SSE calls returned first progress in 40ms and 7ms,
  with committed replies in 2.56s and 2.93s respectively.
- The actual browser used `POST /api/chat/stream`. The order answer contained three
  semantic ordered items and bold order IDs, with no visible `**` markers.
- Desktop 1280×800 and mobile 390×844 checks confirmed Inter loaded, a 16px input,
  a 44px send target, no horizontal overflow and no console errors. Desktop composer
  remained within the viewport. Both chat and admin pages use local assets.
- API tests cover full confirmation/refund/admin workflows, ownership, stale admin
  decisions and rollback. SSE transport tests verify commit-before-result and
  rollback/capacity release even when ASGI response delivery fails.
- An additional live SSE/HTTP check in a temporary schema proposed the damaged
  Rs 450 pizza refund, confirmed it into pending review, approved it through admin,
  verified a stale second decision returned 409, and restored four history messages.
  Its temporary schema was removed; the shared demo was unchanged.

## Review and simplification

Every feature went through an orchestrator-reviewed PR. Review fixes tightened
confirmation, transactions, provider metadata, duplicate actions, quota handling,
eval grading and UI recovery. Repeated eval diff/audit code and unused schema paths
were removed. Strict tool models generate their JSON schemas; JSON and SSE share
safe error mapping. Connection recovery stays inside the submission guard and only
accepts a matching user/assistant pair. Deep Markdown nesting falls back to text.

The runtime remains one small app and one database, each capped at 256 MiB. A
post-test snapshot used about 68 MiB for the app and 188 MiB for PostgreSQL; this
excludes Docker's VM, browser, T3 Code and the OS. No local models, PyTorch, NumPy,
model downloads, agent framework or additional service was introduced.

Login, real payments, maps, voice, a full CommonMark implementation and production
deployment remain outside scope. SSE streams guarded progress and committed answers,
not raw model tokens. No broad load test, external security audit or exhaustive
browser/device matrix was performed.
