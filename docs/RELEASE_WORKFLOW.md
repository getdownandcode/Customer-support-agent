# PR approval and deployment

1. Open a feature PR targeting `main`. CI runs `test` and `web`.
2. In the PR's **Owner approval** Actions run, select **Review deployments**,
   select `owner-approval`, then approve. Only `getdownandcode` is configured as
   the environment reviewer. This job does not deploy anything to Vercel.
3. Merge only after all three checks pass and review conversations are resolved.
   `main` protection applies to administrators too; force pushes/deletion are blocked.
4. Vercel Production may deploy the reviewed merge on `main`. Other branches are
   disabled by `git.deploymentEnabled`; Vercel PR/commit comments are disabled in
   project settings. Keep the Vercel Production branch set to `main`.

Each new PR commit starts a new approval run and cancels the old run, so approve
the final revision. Retargeting a stacked PR to `main` also runs the gate and CI.
Never approve or bypass the environment gate automatically.
The owner chose this Actions gate because GitHub cannot approve a PR authored by
the same account. Native approving-review count is therefore zero; the separate
required **Owner approval** check supplies the explicit owner approval.

The Vercel project was Git-disconnected when this configuration was prepared.
Keep it disconnected until the entire reviewed stack has landed on `main`,
including the OIDC backend and sign-in UI, guided refunds and release-readiness
fixes. The OIDC backend removes the old password flow before its UI layer lands;
intermediate stack commits must not deploy to Production. After the final merge,
record the final main SHA, configure OIDC, apply all migrations and pass the hosted
preparation check from that revision before connecting Git. Connecting earlier
can deploy an incomplete tree. Existing feature branches must include the main-only
`vercel.json` before pushing; the config is evaluated from the pushed revision.

Direct CLI/API deployments are separate from Git automation and must not be used
to deploy unreviewed work. Repository owners can change protection/project settings;
this workflow does not remove their administrative authority.


For a stack, merge the lowest PR first, retarget the next PR to `main`, then wait
for its fresh CI and Owner approval run on the final head. Repeat in dependency
order. A chat instruction to ship does not replace the manual Actions environment
approval. Do not approve that environment through automation or bypass protection.


For coupled changes that must ship together, assemble the tested final tree into
one combined PR against main before requesting Owner approval. Retain component
PRs as review history and close them as superseded once the combined PR exists.
This avoids repeatedly restacking and approving intermediate revisions. The
combined PR still requires the same CI, review and manual Owner approval gate.
