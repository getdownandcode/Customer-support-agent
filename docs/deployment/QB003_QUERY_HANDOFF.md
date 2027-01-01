# QB-003 Query-editor release handoff

Status: **Not applied to either hosted database by this agent. Not merged or deployed.**
PR: https://github.com/getdownandcode/Customer-support-agent/pull/24
Reviewed application head before this runbook addition: `8f3ce87f853fa0a9db87212d82d7d30344040974`.
Its two required CI checks passed. New runbook/SQL changes require review and final CI.

The Vercel plugin has no SQL execution tool. The Default browser profile is now
signed into the existing Vercel team. Query access may require a separate
Verify to Access Database challenge; the owner completes it directly in the
browser. No authenticator code is supplied in chat or copied. Dot can also use
its existing authenticated Vercel browser; no database password or Neon SSO is needed.
Do not request, export or copy Production/Preview secrets.

## Confirm resources before each execution

Existing project: `quickbite-support`, team `getdownandcodes-projects`,
project `prj_YI8vRwnWNLS71vkZaKP4feTYKPEa`.

1. Preview: `quickbite-postgres-preview`, `store_ZWea1SdZMS5OSnqd`.
   Open https://vercel.com/getdownandcodes-projects/quickbite-support/integrations/neon/icfg_RB5olG7svdkfqLAF8UfV7nf1/resources/storage/store_ZWea1SdZMS5OSnqd/guides
   and choose **Database > Query**. Confirm the Preview resource name and store ID.
2. Production: `quickbite-postgres-prod`, `store_LJ7QOi03xeUx1FWt`,
   Neon project `empty-snow-66275098`.
   Open https://vercel.com/getdownandcodes-projects/quickbite-support/integrations/neon/icfg_RB5olG7svdkfqLAF8UfV7nf1/resources/storage/store_LJ7QOi03xeUx1FWt/query
   and confirm the Production name and store ID.

SQL cannot identify the Vercel resource by itself; the resource URL/heading must
also be verified. The owner observed Production at `0004_refund_proposals`, with
`public.request_events` absent. Capture fresh results rather than assuming this
remains true.

## Preview, first

1. Execute [qb003-preflight.sql](qb003-preflight.sql), read-only. Expect one version
   row, `active_schema=public`, `0004_refund_proposals`, and all event-object flags
   false. Capture observation time, server version, database name, resource identity,
   revision and operational counts.
2. Execute the **entire** [qb003-0004-to-0005.sql](qb003-0004-to-0005.sql) as one
   Query submission. It is a single transaction with an exclusive revision-table
   lock, schema/revision/partial-state guards, exact additive DDL and a conditional
   one-row revision update. No IF NOT EXISTS, backfill, reset or data seeding.
   If any statement errors, execute `ROLLBACK;` on that editor session, capture the
   error, and re-run preflight. Do not stamp, remove objects or retry blindly.
3. Execute [qb003-postflight.sql](qb003-postflight.sql), read-only. Expect public,
   `0005_request_events`, eight exact columns, validated PK + two FKs + check,
   three indexes including the PK index, the owned ID sequence, and zero events.
   Compare constraint/index definitions with the migration file. The constraint
   query excludes PostgreSQL 18 NOT NULL catalog entries; verify nullability in
   the column output. Re-run operational counts and reconcile concurrent traffic
   using the rule below.
4. Execute [qb003-preview-smoke.sql](qb003-preview-smoke.sql) **only on Preview**.
   It inserts disposable customer/order/refund/ticket/event rows, checks review
   rollback, closure and the target constraint, reports PASS, then rolls everything
   back. Sequence gaps may remain; no existing rows are modified. This is a SQL
   storage smoke, not an HTTP/auth/business-rule smoke. Recheck counts afterward.
5. Record all evidence before proceeding to Production. Stop on a schema,
   constraint, revision or unexplained data-loss mismatch.

Count reconciliation: preflight and postflight are separate snapshots while the
app remains live. Login, chat and request activity may legitimately change counts
between them, including auth-state cleanup. Do not treat count inequality alone
as migration failure or repeat an already-committed migration. Record timestamps
and deltas; reconcile differences against authorized application activity. The
reviewed migration has no DML on operational tables. Require an explanation for
any apparent data loss before proceeding, without reading/exporting customer
content, disabling security, resetting data, or changing rows to make counts match.
A stable count is supporting evidence, not a proof of full data preservation.

## Production, second

Only after Preview passes: confirm the Production resource, run the same preflight,
apply the identical migration file, then run postflight and operational counts.
**Do not run the Preview smoke or any customer-data mutation on Production.**
The only intended Production changes are the new table/sequence/indexes/constraints
and the Alembic revision update, committed together. Capture read-only health.

## Merge and release

Both databases must be independently confirmed at 0005 before merging. Check final
PR head, recorded code review, required `test`/`web` CI success and no unresolved
review findings. Use the owner's existing approval to squash-merge the one PR.
Do not open another PR or push features directly to main.

Vercel Git is connected to main. Record the exact merge SHA and deployment ID,
wait for Ready, and verify deployment source metadata equals that SHA. If Git does
not deploy it, deploy only that reviewed merged revision to the same project.
Verify `/health`, public shell/assets, signed-out 401 for customer APIs and the
staff boundary. Use an already-authorized session for read-only owned-list/detail
and cross-customer checks if available; otherwise explicitly mark those live checks
not run. Never disable auth or mutate Production for a smoke test. Build success
alone is not database readiness. Record migrations, merge and deployment separately.
