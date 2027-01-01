# QuickBite frontend

React JavaScript with Vite; FastAPI serves the static build from `web/dist`.
There is no separate Node runtime, UI framework, or client-side business logic.

| File | Responsibility |
| --- | --- |
| `react/customer.jsx`, `CustomerChat.jsx` | Workspace, chat, suggestions and navigation |
| `react/useCustomerSession.js`, `useConversation.js` | Auth, scoped drafts, SSE and safe recovery |
| `react/OrdersContent.jsx` | Orders and guided refund confirmation |
| `react/CustomerPanels.jsx` | Request history, ticket replies and notifications |
| `react/admin*.jsx` | Staff refunds and support inbox |
| `api.js`, `core.js` | API validation, CSRF, stream parsing and shared pure helpers |
| `markdown.js`, `view-models.js`, `styles.css` | Text-safe rendering, labels and visual tokens |

The suggestion chips fill an editable draft; only explicit submission sends a message.
Refund confirmations and recovery use the original server token. The frontend must not
decide eligibility, change amounts, infer authorization or replay ambiguous writes.

## Develop and test

```sh
npm ci --prefix web
npm --prefix web run build
npm --prefix web test
npx --prefix web playwright install chromium
npm --prefix web run test:layout
# After uv sync --locked --group dev:
node web/tests/live-workflows.mjs
```

Use `npm --prefix web run dev` for local React iteration against a FastAPI server
on port 8000; the build is used for hosted, Docker, and Python integration tests.
The unit suite preserves pure API/Markdown contracts plus the frozen pre-migration
controller oracle under `tests/legacy`. The `.browser.mjs` suites exercise actual
compiled React flows, including auth, account switches, chat recovery, refunds,
requests, notifications, staff actions and responsive layout. Legacy oracle files
are not built or deployed.
