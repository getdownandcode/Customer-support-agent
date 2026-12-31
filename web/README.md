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

The test suite covers:
- Auth/session bootstrap (`authenticated`, `anonymous`, `local_demo`, `auth_configured: false`, `503`/offline/expired/missing-CSRF states, sanitized error copy without implementation variables).
- Customer vs staff presentation, hidden non-staff admin link, customer-scoped conversation IDs, logout revocation/data clearing, and exact `X-CSRF-Token` propagation on JSON, SSE, and logout POSTs (omitted in explicit local demo).
- JSON API contracts (`listOrders`, `getHistory`, `sendChat`, admin refunds/tickets).
- SSE streaming parser and client (`chunked UTF-8`, `CRLF`, multiline `data:`, keep-alive comments, duplicate/missing terminal events, `error` events, `retry_after`, reader cleanup).
- Safe DOM Markdown rendering (numbered/bullet/nested lists, bold/italic/inline/fenced code, headings, safe `http`/`https` links only, XSS/raw HTML kept literal).
- Chat and admin controller flows (history load, blocked storage, duplicate submits, live progress status, ambiguous disconnect history recovery with zero auto-resubmit, draft preservation, order refresh after actions, admin approve/reject/stale/failed-refresh recovery).
