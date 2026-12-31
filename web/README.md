# QuickBite web UI

Plain HTML, CSS, and JavaScript with self-hosted assets and no build step.

## Files

- `index.html` / `app.js`: support chat with clickable sample questions, live SSE progress status, and the demo customer's orders sidebar. A stable conversation ID is kept in `localStorage` and server history is restored on reload.
- `admin.html` / `admin.js`: local-demo admin page to approve or reject pending refunds and inspect open support tickets.
- `api.js`: HTTP contracts, strict response validation, `{detail}` error handling, and the `POST /api/chat/stream` SSE client (`streamChat` + `sendChat` JSON compat).
- `core.js`: conversation ID, single-flight duplicate guard, recovered-history reconciliation, and refund decision flow.
- `dom.js`: text-only DOM builder (never uses HTML string injection).
- `markdown.js`: safe DOM-based Markdown renderer for assistant replies and policy source excerpts (user messages stay literal plain text).
- `view-models.js`: status labels, status-message sanitization, integer `Rs` formatting, and source/action views.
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
- JSON API contracts (`listOrders`, `getHistory`, `sendChat`, admin refunds/tickets).
- SSE streaming parser and client (`chunked UTF-8`, `CRLF`, multiline `data:`, keep-alive comments, duplicate/missing terminal events, `error` events, `retry_after`, reader cleanup).
- Safe DOM Markdown rendering (numbered/bullet/nested lists, bold/italic/inline/fenced code, headings, safe `http`/`https` links only, XSS/raw HTML kept literal).
- Chat and admin controller flows (history load, blocked storage, duplicate submits, live progress status, ambiguous disconnect history recovery with zero auto-resubmit, draft preservation, order refresh after actions, admin approve/reject/stale/failed-refresh recovery).
