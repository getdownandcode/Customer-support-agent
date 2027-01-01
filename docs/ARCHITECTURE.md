# Architecture

QuickBite is one synchronous FastAPI app and one PostgreSQL/pgvector database.
The React frontend uses JavaScript and Vite to build static customer and staff pages.
FastAPI serves the build and JSON/SSE endpoints on the same origin. Chat and embeddings run
through hosted APIs; no agent framework, local models, Redis, separate Node runtime or vector service.

## Components

| Code | Responsibility |
|---|---|
| `app/main.py` | Startup, safe HTTP errors, health and static pages |
| `app/access.py` | Session ownership, staff-role and CSRF guard; explicit local demo only |
| `app/api/` | Thin chat, customer-order and local-admin routes |
| `app/api/stream.py` | SSE progress, worker-lifetime transactions and disconnect cleanup |
| `app/agent/llm.py` | OpenAI-compatible HTTP client with bounded timeouts/retries |
| `app/agent/loop.py` | Tool budget, history, exact pending actions and confirmation |
| `app/agent/tools.py` | Strict argument schemas and server-scoped dispatch |
| `app/services/` | Order access, cancellation/refund rules, tickets, request events/tracking and admin review |
| `app/rag/` | Heading ingestion, hosted vectors, cached updates and cosine search |
| `app/models.py`, `schemas.py`, `db.py` | Storage constraints, JSON contracts, migrations and transactions |
| `migrations/`, `alembic.ini` | Versioned explicit-schema migrations and legacy baseline adoption |
| `app/services/identity.py` | Verified identity mapping and explicit staff provisioning |
| `web/react/` | Customer chat, orders/refunds, requests/updates and staff React components |
| `web/api.js`, `core.js`, `markdown.js` | Typed-by-contract API transport, recovery helpers and safe text rendering |
| `scripts/seed.py` | Relative-time demo reset; preserves policy chunks; resyncs customer sequence |
| `scripts/provision_identity.py` | Terminal-only identity linking and staff grant/revoke |
| `scripts/prepare_vercel.py` | Explicit hosted setup, migrations, empty-only seed, index and read-only check |
| `evals/` | 50-case live runner, independent mutation audit and deterministic grading |

The API never chooses eligibility or amounts. The LLM never controls customer IDs,
refund amounts, review status, admin operations or confirmation state.

## Request and confirmation flow

```mermaid
sequenceDiagram
    participant User
    participant API
    participant Agent
    participant LLM
    participant DB
    User->>API: Cancel latest order
    API->>Agent: Server customer + conversation + message
    Agent->>DB: Lock conversation and load history
    Agent->>LLM: Tools and history
    LLM-->>Agent: List orders / propose cancel
    Agent->>DB: Store exact pending action in assistant message
    Agent-->>API: Ask for confirmation; no cancellation
    API->>DB: Commit before HTTP success
    API-->>User: Confirm order 1003?
    User->>API: Yes, in a later turn
    API->>Agent: Load stored proposal
    Agent->>DB: Lock scoped order, recheck rules, cancel + refund
    Agent->>DB: Store result and clear proposal
    API->>DB: Commit before HTTP success
    API-->>User: Actual service result
```

A PostgreSQL advisory transaction lock serializes turns for a customer/conversation.
Order writes lock the customer-scoped row; a unique refund-per-order constraint is
the final duplicate guard. Denial or replacement clears the old proposal. The
server generates confirmation text for the stored arguments; inline claims that a
user already confirmed cannot authorize the first turn.

Each attempted tool execution counts toward a maximum of five per turn, including
invalid arguments and failed tools. Exhaustion stops without creating an unsolicited ticket.
Explicit requests for a human agent or ticket can create one ticket; ambiguous requests use
the same pending-confirmation path as other actions. Tools
return recoverable errors to the model; fatal DB/provider failures abort the HTTP
transaction. Opaque provider tool-call metadata is preserved within the model
exchange and is excluded from chat output and persisted message metadata.

## Transactions and storage

An API dependency owns one transaction and commits before returning success.
Services flush but never commit an injected session. Direct calls without an
injected session own their transaction; callers that inject a session own rollback
on failure. Tool savepoints prevent recoverable errors from poisoning the outer
transaction. Cancellation and its refund are atomic.

Money is integer rupees and datetimes are UTC. Tables are `customers`, `orders`,
`order_items`, `refunds`, `tickets`, `messages`, `doc_chunks`, `identities`,
`auth_sessions`, `auth_login_states`, `refund_proposals` and `request_events`. Identity mappings have
unique issuer/subject, a customer FK and a server-controlled customer/staff role. Schema changes use versioned Alembic migrations; a fresh
schema or the compatible seeded legacy schema is adopted without resetting data.
Messages are scoped by customer and conversation. Assistant metadata stores
sources, action results and a pending action tied to its message ID. Policy chunks
store filename, heading, content, embedding model and a 384-dimensional vector.

Business rules and exact service/JSON contracts live in [CONTRACTS.md](CONTRACTS.md).
Tests cover the 24-hour boundary, strictly-more-than-30-minute delay, zero-fee
refusals, quantities, approval threshold, duplicates, ownership, locking and rollback.

## Policy retrieval

At local startup, `init_db` applies versioned migrations (creating the schema and
vector extension on a fresh database, or adopting a compatible legacy schema). If an
embedding key exists, policies are split by `##` headings and indexed. Unchanged
content/model vectors are reused. Changed vectors are validated before atomic
replacement.
Changing the embedding model requires re-indexing; search filters by model ID.

Gemini document/query embeddings request exactly 384 dimensions and are normalized
without NumPy. PostgreSQL computes cosine distance; search returns the top four
sections as grounded source objects. SQLite's JSON-vector search exists only for
key-free unit tests. The model must use retrieved content to answer policy questions,
acknowledge unsupported topics and offer a ticket.

An embedding outage during startup logs a safe warning while orders/admin remain
available. Existing cached vectors remain. `/health` checks the database, not hosted
model readiness; indexing can be retried with `python -m app.rag.ingest`.

On Vercel, builds and cold starts skip this setup. A separate preparation command
applies versioned migrations, seeds only an empty database and indexes policies
before deployment. The app uses managed PostgreSQL/pgvector through a provider pooler;
SQLAlchemy retains no idle connections. Hosted requests use shorter provider
timeouts without automatic retries, plus transaction-local statement/lock limits.
The UI shell/assets are public; customer APIs require OIDC sessions and unsafe
requests require CSRF. Admin routes/assets require the live DB staff role. Auth
database transactions run entirely in worker threads so they do not block SSE's
event loop. Explicit local demo mode is prohibited on Vercel.
See [Vercel deployment](VERCEL_DEPLOYMENT.md) for exact settings and limitations.

## HTTP surface

| Method | Route | Response |
|---|---|---|
| POST | `/api/chat` | Reply, grounded sources and actual action results |
| POST | `/api/chat/stream` | Live progress and one committed result or safe error event |
| GET | `/api/chat/{conversation_id}` | Current customer's persisted history, oldest first |
| GET | `/api/orders` | Current customer's orders, newest first |
| GET | `/api/requests` | Filtered customer-owned request page with keyset cursor |
| GET | `/api/requests/{kind}/{id}` | Owned request with public timeline, legacy-history flag and public ticket replies |
| POST | `/api/requests/ticket/{id}/replies` | Customer-owned public reply on a ticket |
| GET | `/api/admin/refunds` | Pending refunds |
| POST | `/api/admin/refunds/{id}` | Approve/reject a pending refund; stale decisions return 409 |
| GET | `/api/admin/tickets` | Open tickets (legacy list contract) |
| GET | `/api/admin/support/tickets` | Staff ticket inbox with status/assignment filters |
| GET | `/api/admin/support/tickets/{id}` | Staff ticket detail: order, originating conversation, thread |
| POST | `/api/admin/support/tickets/{id}/claim\|assign` | Atomic claim or explicit staff assignment (409 on claim race) |
| POST | `/api/admin/support/tickets/{id}/replies\|notes` | Persist staff public reply or private staff note |
| POST | `/api/admin/support/tickets/{id}/resolve\|reopen` | Close/open ticket and persist request events |
| POST | `/api/admin/support/tickets/{id}/summary` | Optional bounded AI summary (503 on outage) |
| GET | `/health` | Database connectivity |
| GET | `/`, `/admin` | Chat and admin pages |

Validation errors are 422, missing refunds 404, and provider/database errors have
safe string details. Rate limits return 503 with `Retry-After`. The browser preserves
failed drafts and blocks duplicate submissions. Assistant Markdown uses safe DOM
elements; raw HTML stays literal. SSE uses the same error details in a terminal
event after the HTTP stream starts. Four streams can work concurrently. Detected
disconnects abort uncommitted work; uncertain clients reconcile the exact submitted
message against history and lock sending until reload when attribution is unclear.

## Runtime and validation limits

Compose binds app port 8000 and PostgreSQL port 55432 to localhost. Both steady-state
containers have 256 MiB limits. Docker VM and host memory are separate. Demo customer
1 and unauthenticated admin are deliberate local-demo scope; payments are simulated
records, with no external payment integration.

Tests use fake LLMs/embeddings and temporary schemas. Live evals reset six seeded
orders before each case in a separate schema and preserve policy vectors across cases.
A shared pacing wrapper limits request cadence. Errors stay in metric denominators;
latency includes that pacing. Mutation audits are separate from the product services,
and phrase checks cannot establish semantic correctness or production safety.
See [PHASE2_RESULTS.md](PHASE2_RESULTS.md) for the measured configuration and results.


## Guided refund proposals

`app/services/refunds.py` shares a read-only evaluation and locked execution path
between chat and the guided API. `refund_proposals` stores normalized arguments,
evaluation/order snapshots, an expiring token hash and the committed outcome.
`POST /api/refunds/preview` writes only a proposal. `POST /api/refunds/confirm`
locks the owned order before the proposal, rechecks the rules, and commits the
refund/ticket and single-use result together. Competing open proposals become
stale, while retrying a consumed token returns its original result. Both routes
require customer authentication and CSRF. Hosted cold starts never migrate.


## Customer request history

`request_events` targets exactly one refund or ticket and stores the change's
status, public explanation, private-note field and UTC time. Services append events
under their existing mutation locks/transactions, shared by chat and guided flows.
No events are fabricated during migration. Tracking uses a customer-scoped union
for deterministic keyset pages and a single joined statement for consistent detail
status/history. Explicit public DTOs exclude private notes. The React request
section shares the app's session lifecycle, restores detail links on reload, and
refreshes after committed/reconciled actions. No provider or background worker is
involved.

## Staff support inbox

`ticket_messages` stores public staff/customer replies and staff-only private notes
separately from agent `messages`, so staff text never enters model context or
refund confirmation state. Tickets link to the originating conversation/message
only after server-side customer ownership checks; legacy tickets keep null linkage
and show `legacy_context`. Staff inbox routes live under `/api/admin/support/`
and require live staff authorization plus CSRF on writes. Claim uses a conditional
unassigned-row update on PostgreSQL and SQLite and returns 409 to the loser;
replies, notes, resolve and reopen persist in their own transactions with request events. The staff summary endpoint is on-demand,
bounded, tool-free and read-only; private notes are excluded and provider failures
return 503 while the inbox remains usable. Customer tracking shows public replies
only and accepts replies scoped to the owning customer.

## Customer notifications

The refund review, public staff reply and ticket close paths add a notification in the same database transaction as the request event. A unique event/recipient pair deduplicates delivery; a rolled-back event produces no notification. Private notes, customer replies and reopening do not notify. The browser polls while visible; no queue, push service or persistent worker is required.

**Release order:** `0007_notifications` follows `0006_support_inbox`. Apply it before deploying code that writes or reads notifications. It adds storage for new events without backfilling historical events. QB-005 depends on QB-004: resolve the parent review and verify the combined stack before production. To roll back the application, leave the new table in place: existing notifications survive, but events handled by old code during rollback are not captured. A schema downgrade drops notification history and read state; archive them first if a downgrade is unavoidable.
