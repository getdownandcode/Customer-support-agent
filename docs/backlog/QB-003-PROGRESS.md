# QB-003 delivery and validation

QB-003 is delivered in [PR #24](https://github.com/getdownandcode/Customer-support-agent/pull/24),
overriding the backlog's proposed two-PR
split. The owner approved fixes, verification, merge and Production deployment
after code review. The branch starts from the reviewed
QB-001/QB-002 release in PR #23; no feature branch is deployed to Production.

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

- PostgreSQL: **510 passed**, including a representative 0004 upgrade/downgrade,
  preservation, privacy, ownership, equal-timestamp pagination, rollback,
  confirmation replay and concurrent-review event checks.
- SQLite: **471 passed, 39 PostgreSQL-only skips**.
- Web: **104 passed**, including real controller history links and mocked tracking
  pagination, timeline, literal XSS, retry, focus, expiry and stale-response checks.
- Ruff lint/format, whitespace and Compose configuration passed.
- `docker compose up --build -d --wait` succeeded with the existing 256 MiB app
  and database limits. Existing local operational rows were preserved.
- Real Chromium at 1440px and 390px: request cards, local timestamps, review
  timeline and hash navigation checked using mocked request responses. Mobile
  document width equals the 390px viewport; detail heading receives focus.
  Screenshots are local artifacts under `output/playwright/`, excluded from the PR.
  A pre-existing missing favicon produced the only browser console error.

## Review

Separate Standards and Spec review passes checked the full implementation against
main and the ticket. Findings corrected before handoff: extreme timestamp cursors
now return 422, filtering from a detail updates the URL before returning to the
list, and delayed initial loading cannot replace a newer route or account lifecycle.
Regression tests cover each case. The initial reviews were followed by a GPT-6.2 xhigh code review. Its findings
were fixed: session-generation guards, separate error/retry states, Back/deep-link
focus, public database snapshots, cross-tab session binding and logout lifecycle
guards. Targeted regressions cover those paths. Final re-review and CI results
are recorded on the PR.

The final model review also identified a pre-existing QB-001 cross-tab logout
cookie race: an older successful logout response can delete a cookie installed by
a newer sign-in in another tab. This is outside the QB-003 diff and is not changed
by this ticket. It needs a separate authentication contract review. Ticket-specific
follow-ups addressed current-session 401 cleanup after navigation, same-link native
anchors, filter focus and preserving injected edits during ticket closure.

## Release

Code review and final GitHub checks are recorded on the ticket's single PR.
Merge and deployment require passing final CI and the hosted schema migration.
Record the merge SHA, hosted readiness and live smoke results on the same PR. Apply
0005 before release; hosted builds/cold starts never migrate or reset data.
Do not create requests or review real customer records merely to smoke-test
Production. Mutating scenarios use isolated/disposable test data.

Rollback code before downgrading to 0004. Downgrade drops event history only and
preserves current request states; retain an event backup if needed. Old code is
compatible with the added table but cannot record events during a rollback interval.
