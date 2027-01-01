# QB-003 delivery and validation

The owner requested one focused PR containing all of QB-003, followed by review,
passing CI, a merge to main and a Vercel Production release. This overrides the
backlog's proposed two-PR split. The branch starts from the reviewed QB-001/QB-002
release in PR #23; no feature branch is deployed to Production.

## Delivered

- Additive migration 0005 and transactional creation/review/closure events shared
  by cancellation, chat, guided refunds and human handoffs. No legacy backfill.
- Authenticated customer-owned list/detail APIs with filter-bound keyset cursors,
  fixed-snapshot deterministic order, no-store responses, explicit public fields
  and no model calls. Detail reads status and timeline in one SQL statement.
- Your requests cards, type/status filters, Load more, refresh/retry, reloadable
  detail links, honest legacy history, local times backed by UTC, resolved ticket
  labels and simulated-payment explanations.
- Tracking links on persisted chat actions and committed guided results; request
  refresh after successful/handoff/reconciled actions; sign-out/session-expiry
  clearing and rejection of stale asynchronous responses.
- Internal locked ticket-closure service for atomic status/event persistence.
  Staff close/reopen routes, inbox, replies, assignment and notification controls
  remain QB-004/QB-005. No new provider, dependency or running service.

Private notes have a separate nullable storage field; explicit API schemas omit
it. No staff-note editing interface is introduced in QB-003. Existing ticket
summaries remain customer-visible reasons. Legacy requests retain their actual
creation time without invented review/closure events.

## Validation on 2027-01-01

- PostgreSQL: **505 passed**, including a representative 0004 upgrade/downgrade,
  preservation, privacy, ownership, equal-timestamp pagination, rollback,
  confirmation replay and concurrent-review event checks.
- SQLite: **467 passed, 38 PostgreSQL-only skips**.
- Web: **93 passed**, including real controller history links and mocked tracking
  pagination, timeline, literal XSS, retry, focus, expiry and stale-response checks.
- Ruff lint/format, whitespace and Compose configuration passed.
- `docker compose up --build -d --wait` succeeded with the existing 256 MiB app
  and database limits. Existing local operational rows were preserved.
- Real Chromium at 1440px and 390px: request cards, local timestamps, review
  timeline and hash navigation checked using mocked request responses. Mobile
  document width equals the 390px viewport; detail heading receives focus.
  Screenshots are local artifacts under `output/playwright/`, excluded from the PR.
  A pre-existing missing favicon produced the only browser console error.

## Release

Code review, final GitHub checks, merge SHA, hosted migration/readiness and live
read-only smoke results are recorded on the ticket's single release PR. Apply
0005 before release; hosted builds/cold starts never migrate or reset data.
Do not create requests or review real customer records merely to smoke-test
Production. Mutating scenarios use isolated/disposable test data.

Rollback code before downgrading to 0004. Downgrade drops event history only and
preserves current request states; retain an event backup if needed. Old code is
compatible with the added table but cannot record events during a rollback interval.
