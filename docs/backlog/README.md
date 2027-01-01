# Feature backlog

Live URL supplied by the owner: https://quickbite-support-rosy.vercel.app/

These are **planned tickets**, not implemented features. Each file can be copied
into a GitHub issue or handed to an agent in a separate thread. No GitHub issues,
repository settings or deployment settings were changed by this planning task.
The current demo PRD remains the baseline; each feature PR updates the affected
requirements/contracts to match its approved scope.

## Tickets and order

| ID | Ticket | Priority | Depends on |
|---|---|---|---|
| QB-000 | [PR review and production deployment gate](QB-000-release-gate.md) | P0 | None |
| QB-001 | [Customer login and staff roles](QB-001-identity.md) | P0 | None |
| QB-002 | [Guided refund requests](QB-002-guided-refunds.md) | P1 | QB-001 |
| QB-003 | [Refund and ticket tracking](QB-003-request-tracking.md) | P1 | QB-001 |
| QB-004 | [Human support inbox](QB-004-support-inbox.md) | P1 | QB-001, QB-003 |
| QB-005 | [In-app notifications](QB-005-notifications.md) | P2 | QB-003, QB-004 |
| QB-006 | [Answer feedback](QB-006-answer-feedback.md) | P2 | QB-001 |
| QB-007 | [English and Hindi support](QB-007-languages.md) | P2 | QB-001 |

P0 enables safe releases and individual access; P1 completes customer/support
workflows; P2 improves usability. Complete QB-000 before the next Production
release. After QB-001, QB-002, QB-003, QB-006 and QB-007 can be developed in separate
branches, coordinating shared schema/API changes before implementation.

## Rules shared by every ticket

- One focused PR per small delivery; use the proposed PR split for larger tickets.
  Each PR must work on its own, or remain behind a disabled feature flag until its
  dependencies land. No direct feature pushes to `main`.
- Review every commit/diff, fix findings, and pass relevant tests and CI before
  merge. Only the reviewed merge to `main` should trigger **Production** deployment.
  Optional previews use separate data; never deploy a feature branch to Production.
- Stay on Vercel Hobby. Keep hosted chat/embedding APIs and the small plain-JS app;
  no local models or extra always-running services on the 8 GB Mac.
- Runtime storage is PostgreSQL with pgvector. SQLite remains a test adapter.
  Schema changes need versioned migrations, a representative PostgreSQL upgrade
  test and rollback/compatibility notes; never reset deployed data to add a feature.
- Eligibility, amounts, ownership and confirmation stay in Python services. Preserve
  UTC timestamps, integer rupees, source grounding and commit-before-success SSE.
- Include fake-provider tests and UI mock checks as relevant, update docs/contracts,
  and report what passed or was skipped. Do not send keys/customer content to logs.
- After a main deployment, smoke-test read-only pages/history and the affected
  feature using disposable test data; record the deployed commit and results.

## Prompt for another thread

> Read AGENTS.md, docs/PRD.md, docs/ARCHITECTURE.md, docs/CONTRACTS.md,
> docs/backlog/README.md and docs/backlog/<ticket-file>.md. Implement only that
> ticket after checking its dependencies and the current repository state. Create
> a feature branch from current main and follow its proposed small PR split. Add
> meaningful tests and report results. Do not merge your own PR, push directly to
> main or deploy to Production; hand the PR to an independent reviewer. Preserve
> existing data and unrelated local edits. If blocked, report the exact dependency.
