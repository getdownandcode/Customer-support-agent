# QB-002: Guided refund requests

Status: Implemented; combined release PR awaiting merge · Priority: P1 · Dependencies: QB-001

**Goal:** Request a refund through clear order/item/issue cards without composing chat.

**Requirements**
- Select an owned order, complaint and relevant item lines; show the server's
  proposed amount, eligibility explanation or human-handoff outcome.
- Reuse business services for both preview and execution. The browser/LLM cannot
  supply amounts, approval status or eligibility. Keep existing chat working.
- Require an explicit confirmation tied to the exact server-side proposal; recheck
  rules under the order lock on execution. Repeated confirmation returns the same
  outcome without another refund or duplicate ticket.

**Implementation / PR split**
1. Extract shared read-only eligibility calculation where needed; add preview,
   expiring single-use proposal and idempotent confirmation contracts/tests.
2. Add accessible selection/preview/confirm UI, success/pending/handoff states and
   refresh orders/requests after committed results.

**Acceptance criteria**
- A wrong Rs 180 item yields an approved Rs 180 refund; a Rs 450 item is pending;
  cold food yields Rs 50. Fees, report windows and quantities follow current rules.
- Merely opening/previewing/dismissing the flow creates no refund or ticket.
- Tampered, expired, other-customer and stale proposals cannot execute; double-click,
  lost response and retry do not create duplicate writes or invent success.
- Keyboard/mobile layouts and loading/error recovery work with mocked responses.

**Likely scope:** refund services, schemas/API, proposal persistence/migration, web, tests.
**Validation:** service boundaries, confirmation/retry/concurrency tests and UI mocks.

Implementation and validation: [QB-002-PROGRESS.md](QB-002-PROGRESS.md).
