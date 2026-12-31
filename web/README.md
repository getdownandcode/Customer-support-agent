# QuickBite web UI

Plain HTML, CSS and JavaScript with local assets and no build step.

## Files

- `index.html` / `app.js`: support chat with clickable sample questions and the demo
  customer's orders side panel. A stable conversation ID is kept in `localStorage`
  and server history is restored on reload.
- `admin.html` / `admin.js`: local-demo admin page to approve or reject pending
  refunds and view open support tickets.
- `api.js`: frozen HTTP contracts, response validation and `{detail}` error handling.
- `core.js`: conversation ID, single-flight duplicate guard and refund decision flow.
- `dom.js`: text-only DOM builder (never uses HTML string injection).
- `view-models.js`: status labels, integer `Rs` formatting and source/action views.
- `styles.css`: warm, restrained QuickBite styling with responsive and
  reduced-motion support.

## Run the mock API checks

No backend, API keys, browser or packages are needed (Node 18+; tested on Node 24):

```sh
node --test web/tests/*.test.mjs
```

Or from this folder:

```sh
npm test
```
(also `node --test tests/*.test.mjs` from `web/`).

The suite mocks `fetch` and `localStorage` to check success, history, empty, error
and malformed-response flows, stable conversation IDs, duplicate submission
prevention, source/action rendering from API data, XSS-safe DOM/text handling and
admin approve/reject payloads. Controller checks import the real `app.js` and
`admin.js` against a lightweight shared fake DOM (`tests/fake_dom.mjs`) to exercise
history load, blocked storage, duplicate submits, draft retry, action rendering,
admin disabled controls, stale reviews and failed-refresh recovery.

## Local demo serving

In Phase 2 the FastAPI app serves this folder and wires the `/api/*` endpoints.
`admin.html` is the local-demo admin UI (`/admin` in the PRD; server routing is owned
by Phase 2). The UI itself only calls the frozen relative `/api/*` routes.
