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

The Vercel project was Git-disconnected when this configuration was prepared.
Keep it disconnected until the complete auth backend, sign-in UI, guided refunds
and release-readiness changes land. Intermediate stack revisions must not deploy
to Production. After the final merge, record the main SHA, configure OIDC, apply
all migrations and pass the hosted preparation check before connecting Git.

Direct CLI/API deployments are separate from Git automation and must not deploy
unreviewed work. Repository owners can change protection/project settings; this
workflow does not remove their administrative authority. Live hosted smoke tests
and the deployed SHA must be recorded after release.
