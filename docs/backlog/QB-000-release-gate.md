# QB-000: PR review and production deployment gate

Status: Planned · Priority: P0 · Dependencies: None

**Goal:** Production changes only after a reviewed, passing PR merges into `main`.

**Requirements**
- Connect the intended GitHub repository to the existing Vercel Hobby project;
  set `main` as the Production branch. Keep existing secrets and database settings.
- Require PR review and passing checks before merge; protect `main` against direct
  feature pushes using repository controls available to the owner.
- Keep any Preview database separate from Production. Do not add a second deploy
  workflow that races Vercel's Git integration or introduce a paid plan requirement.

**Implementation / PR split**
1. Inspect current GitHub/Vercel settings with the owner; record the target repo,
   project and existing behavior without exposing secrets. If deployment setup is
   still uncommitted, land it through its own reviewed PR before enabling automatic
   deployments; preserve unrelated edits.
2. Configure the review/check/branch gates and main-only Production deployment.
3. Make one harmless docs PR and record review, CI, merge commit and deployment
   evidence. Document remaining manual controls if the account lacks enforcement.

**Acceptance criteria**
- An unmerged branch does not update the Production URL; previews may be optional.
- The docs PR passes checks and review, then its main merge produces a successful
  Production deployment for that commit; `/health` and the protected page work.
- No direct main push, plan upgrade, secret exposure or Production data reset occurs.

**Likely scope:** repository/project settings, `.github/`, deployment documentation.
**Validation:** review/check evidence and an actual Git-to-Vercel release trace.
