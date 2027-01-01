# QuickBite web UI

Plain HTML, CSS, and JavaScript with self-hosted assets and no build step.

## Files

- `index.html` / `app.js`: support chat with account/sign-in state, clickable sample questions, live SSE progress status, and the authenticated customer's orders sidebar. Conversation IDs are scoped per authenticated customer in `localStorage` (unscoped only in explicit local demo) and cleared on sign-out.
- `admin.html` / `admin.js`: staff-gated admin page to approve or reject pending refunds and inspect open support tickets. Non-staff and anonymous visitors do not load admin APIs.
- `api.js`: HTTP contracts, strict response validation (including `GET /api/auth/me` and `POST /api/auth/logout`), in-memory CSRF token attachment on unsafe JSON/SSE/logout requests, `{detail}` error handling, and the `POST /api/chat/stream` SSE client (`streamChat` + `sendChat` JSON compat).
- `auth-ui.js`: shared header account/sign-in/sign-out controls, conditional `Local demo` badge and staff-only `Admin` link, and accessible auth state panels.
- `core.js`: customer-scoped conversation ID helpers, single-flight duplicate guard, recovered-history reconciliation, and refund decision flow.
- `dom.js`: text-only DOM builder (never uses HTML string injection).
- `markdown.js`: safe DOM-based Markdown renderer for assistant replies and policy source excerpts (user messages stay literal plain text).
- `view-models.js`: status labels, status/auth message sanitization, account display labels, integer `Rs` formatting, and source/action views.
- `styles.css`: design-token stylesheet (see `DESIGN.md`) using self-hosted variable Inter (`web/fonts/`, SIL OFL 1.1).
- `DESIGN.md`: color tokens, typography scale, layout, and documented Markdown subset.

## Run the mock API checks

No backend, API keys, browser, or packages are needed (Node 18+):

```sh
node --test web/tests/*.test.mjs
```

Or from this folder:

```sh
npm test
```

The separate browser layout guard is run in CI with mocked APIs and real Chromium.
It requires no database or model credentials:

```sh
npm ci --prefix web
npx --prefix web playwright install chromium
npm --prefix web run test:layout
```

Set `PLAYWRIGHT_CHANNEL=chrome` to use an existing Chrome installation locally.
It checks viewport clipping, chat scrolling, sidebar open/close, and single-request
card/detail navigation on desktop and narrow screens.

The test suite covers:
- Auth/session bootstrap (`authenticated`, `anonymous`, `local_demo`, `auth_configured: false`, `503`/offline/expired/missing-CSRF states, sanitized error copy without implementation variables).
- Customer vs staff presentation, hidden non-staff admin link, customer-scoped conversation IDs, logout revocation/data clearing, and exact `X-CSRF-Token` propagation on JSON, SSE, and logout POSTs (omitted in explicit local demo).
- JSON API contracts (`listOrders`, `getHistory`, `sendChat`, admin refunds/tickets).
- SSE streaming parser and client (`chunked UTF-8`, `CRLF`, multiline `data:`, keep-alive comments, duplicate/missing terminal events, `error` events, `retry_after`, reader cleanup).
- Safe DOM Markdown rendering (numbered/bullet/nested lists, bold/italic/inline/fenced code, headings, safe `http`/`https` links only, XSS/raw HTML kept literal).
- Chat and admin controller flows (history load, blocked storage, duplicate submits, live progress status, ambiguous disconnect history recovery with zero auto-resubmit, draft preservation, order refresh after actions, admin approve/reject/stale/failed-refresh recovery).


## Guided refunds (QB-002)

Each order has a Request a refund button. `refund-ui.js` opens a keyboard-trapped
modal with order selection, complaint radios and relevant full-line checkboxes.
Only the server calculates eligibility, amounts and review status. Preview and
close create no refund/ticket; the separate confirmation button submits the exact
proposal. The preview clears when order, complaint or items change.

Proposal tokens stay in memory. Double-clicks are blocked. Lost/malformed responses
show an uncertain outcome and Retry confirmation reuses the same token, including
after closing/reopening the dialog. Editing is blocked until that request resolves.
Expired/stale proposals offer a fresh eligibility check. Sign-out/session expiry
clears the dialog and ignores late responses. Committed results survive refresh
failure; orders refresh after refund and handoff results. Request tracking is QB-003.

`tests/refunds.test.mjs` covers contracts/CSRF, approved/pending/cold/handoff/refusal
states, no-write dismissal, selection invalidation, duplicate clicks, lost-response
retry, auth/stale/expiry recovery, keyboard focus, literal XSS, and refresh failure.
These are DOM mocks; live browser/mobile screenshots and hosted identity smoke tests
still require the configured deployment.


## Your requests (QB-003)

The support page includes a customer-owned request list with type/status filters,
keyset Load more, refresh/retry, and inline details at `#requests/refund/<id>` or
`#requests/ticket/<id>`. Links also appear on persisted chat actions and committed
guided-refund results. The read-only APIs never call a model. Timelines show local
times backed by UTC `<time>` attributes; closed tickets read Resolved and legacy
rows explain their limited history. Refunds are simulated records, not bank payments.
Account changes clear all request content and invalidate old asynchronous responses.
Run `node --test web/tests/*.test.mjs` for mocked controller and tracking coverage.
