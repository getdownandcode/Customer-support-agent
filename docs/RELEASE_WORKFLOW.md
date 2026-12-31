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
Connect it only after the deployment setup and this release configuration have
landed through reviewed PRs on `main`. Connecting before then can deploy an older,
incomplete main tree. Existing feature branches must include the main-only
`vercel.json` before pushing; the config is evaluated from the pushed revision.

Direct CLI/API deployments are separate from Git automation and must not be used
to deploy unreviewed work. Repository owners can change protection/project settings;
this workflow does not remove their administrative authority.
