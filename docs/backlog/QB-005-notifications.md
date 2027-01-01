# QB-005: In-app notifications

Status: Planned · Priority: P2 · Dependencies: QB-003, QB-004

**Goal:** Customers notice reviewed refunds and new public support replies.

**Requirements**
- Persist notifications for refund decisions, staff replies and ticket resolution;
  link each to the relevant request. Add unread count and mark-read controls.
- Create the notification with its triggering event in the same PostgreSQL
  transaction; use a unique event/recipient key to prevent duplicate notifications.
- Fetch on page open and modest polling only while the page is visible; no permanent
  worker, always-open notification stream or additional service is needed on Hobby.
- Scope every read/write to the recipient. Email/push delivery is a separate future
  ticket requiring consent, provider selection and durable delivery/retry design.

**Implementation / PR split**
1. Add notification migration, event hooks and paginated recipient-scoped APIs.
2. Add notification panel/badge, read actions and visibility-aware refresh behavior.

**Acceptance criteria**
- Committed review/reply/closure creates one correct notification; rollback creates
  none, and retried event handling does not duplicate it.
- Read state/count survive reload; another customer cannot list or mark it read.
- Notification links open the correct request. Empty/offline/error states are usable;
  hidden tabs stop polling and do not replay mutations after reconnecting.

**Likely scope:** models/migrations, event services, API, web, tests.
**Validation:** atomicity/deduplication/ownership tests and polling/read-state UI mocks.
