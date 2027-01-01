# QB-002 delivery and release review

Implemented and reviewed in component PRs [#20](https://github.com/getdownandcode/Customer-support-agent/pull/20)
and [#21](https://github.com/getdownandcode/Customer-support-agent/pull/21), following
QB-001. The remaining work from PRs #18–#22 is consolidated into one combined PR
targeting main. Those component PRs remain review history and are superseded by
the combined delivery, which needs passing CI, recorded review and a squash merge.
The owner removed the separate manual Owner approval gate.

## Delivered

- Shared Python eligibility and execution, preserving chat rules and tool interfaces.
- Migration 0004, customer-bound hashed proposals, exact snapshots, expiry, locked
  rechecks, atomic results and idempotent confirmation. Competing proposals become
  stale, including handoffs; preview creates no refund/ticket.
- Order-card guided UI with complaint/item selection, server preview, explicit
  confirmation, keyboard containment, mobile CSS and error recovery.
- Same-token uncertain retries, no invented success, sign-out cleanup, and order
  refresh after committed refunds/handoffs. Request tracking remains QB-003.

The proposal schema stores its immutable evaluation in JSON alongside the order
snapshot, rather than duplicating every evaluation field as a nullable column.
Result IDs remain foreign keys; proposal status has a database constraint. Tokens
and results are persisted atomically. Proposal history is retained; sustained
production use will require a retention policy.

## Direct review

Reviewed the stack's release configuration, hosted runtime, migration/adoption and
identity/session changes, sign-in UI, and QB-002 diffs. The final review was done
by the implementing agent as requested by the owner. Findings fixed in the stack:

- Retire separate handoff proposals after one confirms; retry the same proposal.
- Read the confirmation clock after acquiring locks; serialize preview snapshots
  with confirmation under the order lock.
- Recover from expiry/staleness after an uncertain UI retry without locking out a
  fresh preview; retain committed outcomes when order refresh fails.
- Preserve exact trailing-slash OIDC issuers; run entire synchronous auth
  transactions in worker threads, retaining asynchronous provider I/O.
- Validate hosted OIDC configuration and the current schema in readiness checks;
  replace stale password deployment instructions and prohibit intermediate stack
  Production deployment.

## Validation on 2027-01-01

- PostgreSQL: 487 passed, using isolated temporary schemas, including migration
  upgrade/downgrade, preservation, concurrency and rollback tests.
- SQLite: 450 passed, 37 PostgreSQL-only skips.
- Web: 87 passed, including order-card integration, CSRF, duplicate/uncertain
  confirmation, focus, auth clearing and literal XSS tests.
- Ruff lint/format, diff whitespace and Compose configuration passed.
- `docker compose up --build -d --wait` succeeded within the existing 256 MiB app
  and DB limits; no host or Docker VM memory setting changed.
- Local read-only smoke: health, UI shell, auth bootstrap, owned orders, admin and
  refund UI asset all returned 200 in explicit local demo mode. Existing customer
  and order rows were preserved; local migrations advanced to 0004.

## Still required for Production

The requested delivery target is main. No hosted provider, secret, hosted database
preparation or Production deployment was performed. Keep Vercel disconnected until
the complete reviewed stack lands. Configure OIDC and hosted environment values,
run preparation/check from final main, then record the deployed SHA and live
sign-in/isolation/staff/logout and guided-refund smoke results using disposable
data. Browser/mobile screenshots and a real-provider smoke test were not run.
