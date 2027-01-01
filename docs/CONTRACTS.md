# Shared contracts (Phase 0)

These contracts freeze the interfaces before parallel work. The original PRD and
architecture still define product behaviour. Workers report needed interface changes
to the orchestrator instead of editing files outside their ownership.

## Python and transactions

- Public function names and positional arguments match `ARCHITECTURE.md`.
- Services, retrieval and the agent are synchronous. Optional keyword-only `session`
  injection makes tests and API transactions independent of global state.
- Use `app.db.session_scope(session)`: an injected session is never committed or
  closed by a service; an owned session commits on success and rolls back on error.
  Services flush writes. Returned orders have eagerly loaded items.
- Service writes must lock the customer-scoped order row before checking eligibility
  and writing (`SELECT ... FOR UPDATE` in Postgres). The unique constraint on
  `refunds.order_id` is the final duplicate guard. Do not leave cancellation half-applied.
- `get_order` raises `OrderNotFoundError` for both nonexistent and other-customer orders.
  Mutating services return `Result(ok=False, ...)` for business failures. Ticket creation
  raises the same ownership error for an inaccessible order. Never disclose its contents.
- Use integer rupees and aware UTC datetimes. `OrderItem.price` is the per-unit price;
  selected item IDs represent full line quantities. Reject unknown or duplicate item IDs.

## Service results (task A)

`Result` is a Pydantic model with `ok`, `message` and JSON-compatible `data`.

- Successful cancellation/refund: `data` includes `order_id`, `refund_id`, `amount`
  and `refund_status` (`approved`, `pending`, `rejected`). Cancellation is always a
  full, approved refund, independent of the Rs 300 problem-refund review threshold.
- Human handoff: create a ticket and include `ticket_id` and `handoff: true` in data.
  A handoff is `ok: false` because the requested refund was not performed.
- `not_arrived` always hands off, including after the report window. Duplicate
  requests hand off, including after rejection. Cancellation counts as a refund.
- Item and cold complaints require a delivered order and a report no later than
  24 hours after delivery. Exactly 24 hours is allowed. Late means strictly more
  than 30 minutes: for delivered orders use `delivered_at - eta`, otherwise `now - eta`.
  Late refunds may apply while on the way; the report window applies once delivered.
  Placed, preparing or cancelled orders do not qualify for a late refund.
- A zero delivery fee produces an explanatory refusal, not a zero-amount refund.
- `review_refund(refund_id, decision)` accepts only `approved`/`rejected` and only
  changes pending refunds. It is an admin-only service, never an LLM tool.

## Retrieval (task B)

- `ingest_policies` replaces all chunks in one transaction, splitting by `##`.
  Return the count. Repeating ingestion must not duplicate sections.
- `Source` has `source`, `section`, `content`, `score`. Source filenames are relative
  to `docs/policies/` (for example `refunds.md`); section is the heading text.
- Use hosted Gemini `gemini-embedding-001` with `outputDimensionality: 384` via
  `EMBEDDING_BASE_URL` (default Gemini v1beta), `EMBEDDING_API_KEY`, `EMBEDDING_MODEL`.
  Use HTTPX directly, `x-goog-api-key` headers, `:batchEmbedContents` or `:embedContent`,
  and the protocol's document/query task type. Validate dimensions, count and finite
  values, and normalize vectors without NumPy. Set timeouts and bound retries.
- Inject the `Embedder` protocol in tests: no downloads or API keys during pytest.
  No local embedding model, sentence-transformers, PyTorch or model server is allowed.
  This overrides the original local BGE requirement for the user's 8 GB Mac.
- Request and store exactly 384 dimensions to preserve the shared database schema.
  The [Gemini embedding docs](https://ai.google.dev/gemini-api/docs/embeddings)
  document flexible output dimensionality and retrieval task types.
- Persist policy vectors in Postgres; skip unchanged ingestion to avoid repeat API
  calls. Store the model ID in `DocChunk.embedding_model`, explicitly setting it from
  settings, and require re-ingestion after model changes. Never search mixed model spaces.
- Use cosine similarity; higher scores are better. PostgreSQL must use pgvector.
  SQLite's JSON vector column is only a deterministic test adapter.
- Expose an ingestion CLI (`python -m app.rag.ingest`) and document its behaviour
  to the orchestrator. Policy ingestion/startup wiring belongs to Phase 2.

## Agent (task C)

- `LLMClient.complete(messages, tools)` returns one OpenAI-compatible assistant
  message (`content`, optional `tool_calls`). Tests inject a scripted fake.
- `OpenAICompatibleClient` reads all three `LLM_*` settings, uses HTTP timeouts and
  bounded failures, and never includes keys in errors. No provider-specific key discovery.
- Tool schema names equal interface function names. Exclude `customer_id`, amounts,
  approval status and admin functions from model-controlled arguments. Reject unexpected
  arguments. Add the server's customer ID at execution time, even for tickets.
- Return a `ChatResponse` with `reply`, `sources: list[Source]`,
  `actions: list[Action]`, and nullable `pending_action_id`. An Action is `{tool, result: {ok, message, data}}`.
- Persist user and assistant turns in `messages`, scoped by customer and conversation.
  Assistant `meta_json` contains `sources`, `actions` and `pending_action` (or null).
  `pending_action` follows the `PendingAction` schema and is server-generated.
- Ask for confirmation without executing a cancellation/refund. Only an explicit
  affirmative in a **later user turn**, bound to the displayed `pending_action_id`,
  can execute the exact stored proposal. Compare IDs under the conversation lock. The LLM
  cannot grant confirmation, change its arguments or synthesize an earlier user turn.
  A matching denial clears the pending action. A stale or missing decision ID never
  executes or cancels a newer proposal: return no actions and re-present the current
  request for a fresh decision. If none remains, ask the user to describe their request.
  Ordinary replacement turns clear the old proposal. Preserve state over reloads.
- Ticket creation requires an explicit customer request for a ticket or human agent.
  Ambiguous offers use the same server-generated pending action and confirmation flow;
  multiple tool calls in one turn cannot create duplicate tickets.
- Count each individual attempted tool execution toward the five-call limit, including
  invalid tools and tool errors. Exhaustion stops with a continuation hint and never creates
  an unsolicited ticket. Existing confirmed service handoffs remain valid.
- Tool errors return `Result` to the model. Enforce the budget even for parallel
  tool-call batches. Unsupported policies offer a ticket; off-topic requests are declined.
- Ground citations in actual retrieved chunks; do not trust model-invented source metadata.
- Test against monkeypatched service/RAG stubs inside task C's owned test file.

## HTTP and UI (task D, integration in Phase 2)

- Demo customer is always server-configured ID 1. Admin is local demo only.
- `GET /api/orders` -> JSON array of `OrderOut` (newest first).
- `POST /api/chat` -> `ChatResponse`; request is
  `{conversation_id, message, pending_action_id?}`. IDs are positive integers.
  Clients echo the ID from the proposal they actually displayed, not a new history
  lookup at send time. Responses include `pending_action_id` (null without a proposal).
  Older clients may still omit this field for ordinary chat, but unbound Yes/No is
  intentionally fail-closed. They must upgrade to send the proposal ID for decisions.
- `GET /api/chat/{conversation_id}` -> array of `MessageOut` in ascending ID order.
  Use assistant `meta_json.sources/actions` to restore source/action displays. Restore
  the last assistant proposal ID from `meta_json.pending_action.proposed_at_message_id`.
  Never silently replay a confirmation after a stale response or failed connection.
- `GET /api/admin/refunds` -> array of pending `RefundOut`.
- `POST /api/admin/refunds/{id}` with `{decision: "approved" | "rejected"}` -> `Result`.
- `GET /api/admin/tickets` -> array of open `TicketOut`.
- API failures use FastAPI's `{detail: string}` with an appropriate non-2xx code.
  The UI checks HTTP status and renders all content as text, never unsanitized HTML.
- UI owns a stable conversation ID in localStorage, reloads server history, prevents
  duplicate submissions, refreshes orders after actions, and implements loading/error states.
- UI uses React JavaScript built with Vite and local assets. Add a runnable mock API check under
  `web/` without requiring real backend endpoints. Do not edit backend files.

## Identity mapping (QB-001 part 1)

- `identities` is unique on `(issuer, subject)` with a customer FK and a
  server-controlled `role` (`customer` default or `staff`). No role is accepted
  from browser/provider claims; current HTTP/SSE/admin behavior is unchanged until
  part 2 enforces authentication/roles.
- `resolve_identity(issuer, subject, *, display_name=None, session=None)` maps a
  verified identity to its existing customer or creates a new customer with role
  `customer`; it never defaults to customer 1 and handles duplicate insertion
  atomically without orphan customers.
- `provision_identity(issuer, subject, *, customer_id, staff=None, session=None)`
  explicitly links an existing customer (including demo customer 1), refuses
  remapping an identity bound to another customer, and grants/revokes staff only
  when `staff` is explicitly true/false. `set_staff_access(..., staff=...)` changes
  the role of an already-provisioned identity only. The terminal CLI is
  `python -m scripts.provision_identity` (`link`, `grant-staff`, `revoke-staff`).
- Schema changes are Alembic revisions with frozen explicit schemas; migrations
  run in explicit setup/preparation, never hosted cold starts.

## Authentication, sessions, and authorization (QB-001 parts 2–3 backend)

- `GET /api/auth/me` is a public `Cache-Control: no-store` bootstrap endpoint
  returning `{authenticated: boolean, local_demo: boolean, role: "customer" |
  "staff" | null, customer: {id: int, name: string} | null, csrf_token: string |
  null, login_url: "/auth/login", auth_configured: boolean}`.
  - Anonymous requests return `200` with null `role`, `customer`, and `csrf_token`.
  - Explicit `LOCAL_DEMO_MODE=1` (allowed only off Vercel) returns `200` with
    `authenticated: true`, `local_demo: true`, `role: "staff"`, the demo customer,
    and `csrf_token: null`.
  - Setting `LOCAL_DEMO_MODE=1` on Vercel (`VERCEL=1`) fails closed with `503`.
- `GET /auth/login` initiates Authlib 1.10 OIDC authorization-code + PKCE (`S256`)
  sign-in against the fixed configured `PUBLIC_BASE_URL` callback
  (`<PUBLIC_BASE_URL>/auth/callback`) with a DB-backed single-use state row and
  `HttpOnly` `SameSite=Lax` browser binding cookie.
- `GET /auth/callback` consumes the state row atomically, verifies issuer, audience,
  signature, expiry, and nonce via Authlib, discards raw provider tokens, resolves
  the verified `(iss, sub)` through `resolve_identity` (always `customer` role for
  new accounts; provider role claims ignored), rotates any existing session cookie,
  sets an opaque DB-backed session cookie, and redirects (`303`) to `/`.
  Cancellation/errors create neither an identity nor a session.
- `POST /api/auth/logout` revokes the DB session, clears the session cookie, and
  returns `{ok: true}`. Session-authenticated requests must supply `X-CSRF-Token`.
- Every unsafe session-authenticated request (`POST /api/chat`,
  `POST /api/chat/stream`, `POST /api/auth/logout`, `POST /api/admin/refunds/{id}`)
  must include the session's `X-CSRF-Token` header; missing/mismatched tokens
  return `403` before mutation or SSE streaming starts.
- Customer tracking GETs (`/api/orders`, `/api/orders/showcase`,
  `/api/chat/{conversation_id}`, `/api/requests` and its details, and
  `/api/notifications`) require the same session's `X-CSRF-Token` from
  `/api/auth/me`; missing/stale tokens return `401` with `Cache-Control: no-store`.
  Refresh the session; pre-upgrade browser clients must reload the full page.
  Explicit local demo mode needs no token.
- All customer JSON/SSE endpoints require an authenticated session (or explicit
  local demo mode) and are scoped strictly to the session's live DB `customer_id`.
- All `/api/admin/*` routes and `/admin`, `/admin.html`, `/admin.js` (plus
  normalized/encoded aliases) require live DB `identities.role == "staff"`.
- Error codes: `401` unauthenticated, `403` unauthorized or CSRF failure, `503`
  missing/invalid auth configuration.
- `DEMO_ACCESS_PASSWORD` is deprecated and never used as a hosted auth fallback.
- Migration `0003_auth_sessions` adds `auth_sessions` and `auth_login_states`.
  Hosted cold starts never run migrations.

## Streaming chat (Phase 2)

- `POST /api/chat/stream` accepts the same `ChatRequest` as `/api/chat`. The JSON
  endpoint remains available. The response is `text/event-stream` with no buffering.
- `status` events contain `{message: string}`: fixed, user-facing progress emitted
  as the agent works. Comments are keep-alive heartbeats, not answer text.
- One terminal `result` event contains the exact `ChatResponse`, emitted only after
  the worker's transaction commits. No uncommitted success or action is displayed.
- One terminal `error` event contains `{detail: string, status: number}` and optional
  `retry_after`. Once streaming starts, the HTTP status is 200; clients must handle
  the error event. Request validation still returns normal HTTP 422 JSON.
- SSE owns its session for the worker lifetime. A detected disconnect aborts work
  before commit. Commit can win a disconnect race and lose the result frame, so
  clients reconcile history rather than automatically resubmitting an action.
- Four streams can work concurrently. Status queues are bounded by the agent's
  five-tool budget. The optional `run_agent(..., progress=callback)` keyword leaves
  existing callers unchanged. Progress messages never authorize an action.
- Streaming is live operational progress with a final committed answer, not raw
  model tokens or a simulated typing animation. Assistant formatting uses safe DOM
  elements; HTML from messages must never execute.


## Guided refunds (QB-002)

- `POST /api/refunds/preview` accepts only `{order_id, reason, item_ids?}`. IDs are
  strict positive integers; selection is normalized to sorted unique item IDs.
  Ownership comes from the session. Extra amount/status/customer fields return 422.
- Preview returns `{order_id, reason, item_ids, outcome, message, amount,
  refund_status, proposal}`. Outcome is `eligible`, `handoff`, or `ineligible`;
  amount/status are null for handoffs/refusals. Proposal is null for a refusal,
  otherwise `{token, expires_at}`. No refund or ticket is created by preview.
- `POST /api/refunds/confirm` accepts only `{proposal_token}` and returns
  `{proposal_status: "consumed", replayed, result: Result}` after commit. A handoff
  has `result.ok == false` and `result.data.handoff == true`. Refunds are simulated.
- Both routes require customer authentication and session CSRF, and use no-store.
  Unknown, tampered and other-customer tokens return the same 404. Expired tokens
  return 410, changed proposals 409; these status transitions persist.
- Migration `0004_refund_proposals` adds customer-bound hashed tokens, normalized
  arguments, JSON evaluation/order snapshots, expiry/status, result foreign keys
  and the exact saved Result. Raw tokens are returned once and never persisted.
  Default lifetime is 600 seconds, configurable by `REFUND_PROPOSAL_TTL_SECONDS`
  (60–3600). No cleanup process is required for correctness; rows are retained for
  retry history and will need a retention policy for sustained production traffic.
- Confirmation locks Order then Proposal, reads the clock after lock acquisition,
  rechecks shared Python rules and the exact snapshot, and atomically consumes the
  proposal with its refund/ticket. Other open proposals for that order become stale.
  A consumed token replays its saved outcome even after expiry or later admin review.
  Retrying cannot create another refund or ticket. Injected sessions never commit.
- Existing chat service/tool signatures and refund rules are preserved. Guided
  preview/confirmation are HTTP-only and never exposed as model tools.
- Historical rollback note (superseded by the QB-004 rollback restriction below): roll code back before downgrading to `0003_auth_sessions`; downgrade
  drops only proposal history, preserving refunds, tickets, identity and orders.


## Request tracking (QB-003)

These are additive interfaces; existing chat, guided-refund and admin contracts
are unchanged. Tracking GETs additionally send the bootstrapped session's
`X-CSRF-Token` to bind the tab to that session. A missing/mismatched token returns
401 before reading any request, preventing account-switch pagination from mixing
cached accounts. Explicit local demo retains its existing bypass. Reads use
`Cache-Control: no-store` and make no LLM/embedding calls.

- `GET /api/requests?limit=20&cursor=...&kind=refund|ticket&status=...` returns
  `{items: RequestSummary[], next_cursor: string | null}`. Limit is 1–50; both
  filters are optional. Status values remain `pending`, `approved`, `rejected`,
  `open`, `closed`. Incompatible type/status filters return an empty list.
- `RequestSummary` is `{kind, id, order_id: int | null, amount: int | null,
  reason: string, status, created_at}`. Ticket reason is its customer-visible
  summary. Refund ownership comes from its order; ticket ownership comes from
  its customer. Client customer IDs and identity headers grant no access.
- Ordering is creation time descending, kind descending, then ID descending.
  The opaque cursor binds to filters and the last row's exact UTC timestamp,
  kind and ID. At a fixed data snapshot every matching row appears once, even
  with equal timestamps and overlapping refund/ticket IDs. This is live keyset
  pagination, not a durable frozen snapshot: refresh to include newer requests
  or status changes. A malformed/filter-mismatched cursor returns 422.
- `GET /api/requests/{kind}/{id}` returns the summary plus `legacy_history` and
  `events: [{id, kind, status, customer_message, created_at}]`, ordered by event
  ID (transaction order within that request). Current status and events are
  read as public column snapshots in one SQL statement, without refreshing or
  overwriting caller-owned ORM objects. Missing and other-customer requests share 404.
- Migration `0005_request_events` adds constrained refund-or-ticket event targets.
  Cancellation, chat/guided refunds, handoffs and ticket creation write a creation
  event in the mutation transaction. Refund review writes a reviewed event under
  the refund lock. `close_ticket(ticket_id, *, session=None)` is an internal
  service with a ticket lock and one closure event, never a customer route or
  model tool. Staff HTTP close/reopen controls belong to QB-004.
- Injected sessions never commit. Rollback removes both the status/record change
  and its events; duplicate confirmation/review/closure cannot add another event.
  Public event explanations are separate from nullable private staff notes;
  API DTOs whitelist public fields and never serialize ORM objects directly.
- Existing rows receive no backfilled events. Missing creation events mean
  limited legacy history, even if a later review is recorded. Keep the actual
  request creation timestamp and show no invented old event times.
- UI links use `#requests/{kind}/{id}`, including restored chat actions and guided
  results. The existing auth lifecycle clears requests and ignores in-flight old
  responses after logout/session expiry. Detail loads and pagination use safe
  text DOM, native links/filters and local-time `<time datetime="UTC">` elements.
- Apply migration 0005 before deploying QB-003. Old code remains compatible with
  the added table but cannot record new events. Roll code back before any downgrade
  to 0004; it drops tracking events only, preserving all requests and their current
  statuses. After an old-code interval, gaps in event history cannot be recovered.

## Support inbox (QB-004)

Additive staff and customer-reply interfaces; existing chat, guided-refund, admin
and tracking contracts remain valid. Unsafe routes use session CSRF protection in
hosted mode; explicit local demo retains its existing bypass. All responses use
`Cache-Control: no-store` and make no LLM calls except the explicit summary endpoint.

- Customer replies: `POST /api/requests/ticket/{ticket_id}/replies` accepts
  `{body: string}` (1–4000 non-blank chars, extra keys rejected) for the signed-in
  customer's own ticket and returns the public reply. `GET /api/requests/{kind}/{id}`
  now includes `replies: [{id, author_type, body, created_at}]` for tickets; only
  `visibility='public'` rows are selected and private notes, visibility, author
  identity IDs and private-note fields are never serialized. Missing/other-customer
  tickets return 404.
- Staff routes (live DB staff identity or local demo; all routes require staff):
  - `GET /api/admin/support/tickets?status=open|closed|all&assignment=all|unassigned|mine&order_id=&customer_id=`
    returns `StaffTicketSummary[]`: ticket fields plus `customer_name`,
    `origin_conversation_id`, `legacy_context`, `assigned_identity_id`,
    `assigned_at` and `assigned_to_me`. Defaults are `status=open`,
    `assignment=all`.
  - `GET /api/admin/support/tickets/{id}` returns the summary plus `order` (owned
    order context with items when linked), `conversation_messages` (only
    `customer_id == ticket.customer_id` rows from the linked conversation) and
    `thread` (public replies and private notes, oldest first).
  - `POST /api/admin/support/tickets/{id}/claim` atomically assigns an unassigned
    ticket to the caller using a row lock on PostgreSQL. A lost race returns 409
    with the winner's identity; `assigned_at` marks occupancy, including local demo
    staff whose identity ID is null.
  - `POST /api/admin/support/tickets/{id}/assign` accepts `{identity_id: int}` and
    requires an existing staff identity; non-staff IDs are rejected. Reassignment
    is explicit and locked.
  - `POST /api/admin/support/tickets/{id}/replies` and `/notes` accept
    `{body: string}` (1–4000 non-blank chars, extra keys rejected) and return a
    `Result`. Public replies are visible in customer detail; private notes are
    staff-only and the database check constraint forbids private customer messages.
  - `POST /api/admin/support/tickets/{id}/resolve` closes an open ticket and writes
    a `closed` request event; already-resolved returns 409.
    `POST /api/admin/support/tickets/{id}/reopen` opens a closed ticket and writes a
    `reopened` request event; already-open returns 409.
  - `POST /api/admin/support/tickets/{id}/summary` returns
    `{summary, generated: true, label: "AI-generated summary"}`. It is on-demand,
    read-only, staff-only, uses a bounded transcript/public-thread prompt (private
    notes excluded) and hosted LLM with no tools; provider/configuration failure
    returns 503 without changing ticket state or blocking inbox reads/actions.
- Staff replies/notes live in `ticket_messages`, never in agent `messages`; they do
  not authorize refunds, alter orders or become customer confirmation. Handoffs
  link to the server-verified conversation and originating message only after
  checking customer ownership; legacy rows remain null and are labeled
  `legacy_context: true`. Conversation reads always filter by ticket customer ID,
  so colliding conversation IDs cannot cross customers.
- Migration `0006_support_inbox` adds ticket origin/assignment columns (origin
  message FK `ON DELETE SET NULL`), `ticket_messages`, and extends the request-event
  check constraint for `reopened`. Existing tickets keep null linkage and are never
  backfilled. Populated downgrade is refused; never run a 0005 reader against
  reopened history. Use the quiesced archival/matched-snapshot path below.

QB-004 review corrections: the staff inbox retains its array response and accepts
`before_id`, ordered by descending ticket ID with bounded pages of 100. Load more
uses the last ID and cannot omit older tickets at a fixed snapshot. Summaries select
at most 20 owned conversation records and 20 public replies in SQL, excluding
private notes, and release the HTTP auth/read transaction before provider I/O.
All successful staff support endpoints set no-store.

Rollback restriction: never switch to the 0005 reader while reopened events exist.
Quiesce traffic and archive the full 0006 database (including replies/notes/events)
before rollback. Restore a matched pre-upgrade code+database snapshot offline, or
keep 0006-compatible readers. The downgrade refuses populated replies or reopened
history instead of deleting it. Ordinary code rollback must not silently lose data.

## Customer notifications (QB-005)

| Route | Response |
| --- | --- |
| `GET /api/notifications?limit=20&cursor=…` | `{items, next_cursor, unread_count}`. Omit the cursor for the first page; pass the returned opaque cursor for the next. A null cursor ends the list. |
| `POST /api/notifications/{id}/read` | `{id, read_at, unread_count}`. Repeating a successful read preserves the original timestamp. Missing and other customers' IDs both return 404. |

Each item contains `id`, `kind` (`refund_reviewed`, `ticket_reply` or `ticket_resolved`), `request_kind` (`refund` or `ticket`), `request_id`, `message`, `created_at` and nullable `read_at`. Links use the request kind and ID, not the notification ID. The unread count is for the recipient's entire inbox, not just this page. Both routes are bound to the current customer session, use the existing tab-binding checks and return `Cache-Control: no-store`; marking read also requires CSRF protection.
