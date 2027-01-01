# QB-004: Human support inbox

Status: Planned · Priority: P1 · Dependencies: QB-001, QB-003

**Goal:** Staff can pick up a handoff, reply and resolve it with full context.

**Requirements**
- Add a staff-only ticket inbox with filters, atomic claim/assignment, thread view,
  public replies, private notes and close/reopen actions.
- Link handoffs to the exact originating customer/conversation. Show order context
  and an optional hosted-model summary clearly labeled as generated; original
  messages remain available and summary failure must not block staff work.
- Separate staff reply persistence from agent instructions. Staff text, notes and
  generated summaries cannot authorize a refund or become customer confirmation.
- Show public replies in the customer's request detail; private notes stay private.

**Implementation / PR split**
1. Add conversation linkage, assignment/replies/notes migrations, services and APIs;
   preserve older tickets without guessing their originating conversation.
2. Build staff inbox and customer reply views; add optional bounded summary generation
   on demand, never a required background job.

**Acceptance criteria**
- Two staff claiming the same ticket yield one winner and a clear conflict.
- Only staff can assign/note/resolve; customers can read/reply only to their own
  threads and never receive private notes through API, history, exports or summaries.
- Resolution/reopening persists correct request events. Handoff transcript linkage
  cannot cross customers; legacy tickets are labeled when context is unavailable.
- Summary outage leaves the inbox usable; no staff message bypasses refund rules.

**Likely scope:** tickets/messages, services, agent handoff linkage, API, web, tests.
**Validation:** role/privacy/claim-concurrency/rollback tests and staff/customer UI mocks.
