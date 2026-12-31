# QB-006: Answer feedback

Status: Planned · Priority: P2 · Dependencies: QB-001

**Goal:** Collect useful answer feedback and turn recurring problems into eval cases.

**Requirements**
- Add Helpful/Not helpful controls to persisted assistant replies, with optional
  categories and a bounded comment. Customers may change their rating.
- Store one rating per customer/assistant message; the API validates ownership and
  message role. Add a stable assistant message ID to JSON/SSE/history if needed,
  preserving existing consumers.
- Add a staff-only aggregate/filter view of counts and reported issues. Limit
  access to comments; no provider secrets or automatic export of full conversations.
- Feedback is a review signal, not model training or permission to change policies.

**Implementation / PR split**
1. Add feedback schema/migration, scoped upsert API and stable message ID contract.
2. Add accessible reply controls and staff overview; document how a reviewed report
   becomes an anonymized deterministic eval fixture.

**Acceptance criteria**
- Rating/edit/reload shows one current vote; retries do not inflate totals.
- Other-customer, missing and user-message targets are rejected; long comments are
  bounded, and HTML remains harmless text in customer and staff views.
- Staff totals match stored votes; a normal customer cannot access reports/comments
  from other users. Feedback never mutates the original reply or refund outcome.

**Likely scope:** models/migrations, chat schemas, API, web, eval documentation, tests.
**Validation:** ownership/upsert/aggregation/input tests and reply/staff UI mocks.
