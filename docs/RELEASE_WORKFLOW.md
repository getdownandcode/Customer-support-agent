# PR review and deployment

1. Open a feature PR targeting `main`. Required CI checks are `test` and `web`.
2. Review every commit/diff, fix findings, and resolve review conversations. Record
   the review and validation in the PR before merging. Never push features directly
   to main.
3. Merge only when both required checks pass on the final, up-to-date revision.
   Main protection applies to administrators too; force pushes and deletion remain
   blocked. Keep strict up-to-date checks enabled.
4. Vercel Production may deploy the reviewed merge on main. Feature branches stay
   disabled by `git.deploymentEnabled`; keep the Production branch set to main.

The owner explicitly removed the separate manual **Owner approval** Actions gate.
There is no environment approval step for PR merges. The gate workflow is removed
and main requires `test` and `web`; code review remains part of the release process.
GitHub cannot approve a PR authored by the same account, so the existing native
approving-review count remains zero. Document the review instead of treating
successful CI alone as a code review.

For coupled changes that must ship together, assemble the tested final tree into
one combined PR against main. Retain component PRs as review history and close them
as superseded once the combined PR exists. Squash-merge the reviewed combined PR
when its CI passes. Independent small features should still use focused PRs.

Vercel project `quickbite-support` is connected to Git with Production branch
`main`. Keep its existing Preview and Production Neon resources separate. Before
merging, execute the reviewed guarded migration through the Vercel Query editor:
Preview first with disposable-data validation, then Production with read-only
postflight checks. Both database revisions must be confirmed before the merge.
See [the existing-project deployment runbook](VERCEL_DEPLOYMENT.md). Do not
provision/reconnect databases, rotate credentials, seed/reset data, export secrets
or run migrations at build/startup. If SQL access is unavailable, hand Dot the exact
reviewed migration and checks, not a request for secrets.

After merge, verify the exact merged SHA is deployed to Production and record
schema, health and authorization evidence separately from build success. Direct
CLI/API deployments must use the same reviewed merged revision. Live authorized
checks that could not be run must be reported explicitly.
