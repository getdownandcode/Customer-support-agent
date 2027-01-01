# QB-003: Refund and ticket tracking

Status: Implemented in PR #24; awaiting owner inspection · Priority: P1 · Dependencies: QB-001

**Goal:** A customer can see what happened to each support request after chat ends.

**Requirements**
- Add a paginated "Your requests" list and detail view for owned refunds/tickets,
  with order, amount where relevant, status, reason and UTC-backed local timestamps.
- Persist creation/review/closure events in the same transaction as each change.
  Preserve existing refund statuses (`pending`, `approved`, `rejected`) and ticket
  statuses (`open`, `closed`); describe closed tickets as resolved in the UI.
- Keep customer-visible explanations separate from private staff notes. Existing
  rows may show a limited legacy history; never fabricate old event timestamps.
- Explain that refunds are simulated records, not confirmed bank payments.

**Implementation / PR split**
1. Add event storage/migration, shared event writes and scoped list/detail APIs.
2. Add request cards/timeline, filters, empty/error states and links from chat actions.

**Acceptance criteria**
- A pending refund later approved/rejected by staff shows the correct amount,
  reason and event order after reload; a rolled-back review adds no event.
- Ticket creation/closure and legacy rows display honestly without invented events.
- Another customer's IDs reveal no request or staff-only data. Pagination has
  deterministic ordering and cannot skip/duplicate rows at a fixed data snapshot.
- Read-only views require no LLM calls; mobile and keyboard navigation work.

**Likely scope:** models/migrations, services, customer APIs, web, tests.
**Validation:** event atomicity/ownership/pagination tests, migration test and UI mocks.


Delivery and validation: [QB-003-PROGRESS.md](QB-003-PROGRESS.md).
The owner requested one PR for the full ticket, overriding the proposed split.
