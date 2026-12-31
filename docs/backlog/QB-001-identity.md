# QB-001: Customer login and staff roles

Status: Ready for owner review — parts 1–3 stacked in PRs #17–#19 · Priority: P0
Dependencies: QB-000 before Production release. See [progress and remaining work](QB-001-PROGRESS.md).

**Goal:** Customers see their own data; staff alone can use support/admin controls.

**Requirements**
- Integrate a hosted identity provider through an established OIDC/session library;
  document provider choice and costs before adding a dependency. No custom password
  storage. Provision staff access explicitly, never from client-supplied roles.
- Map verified identities to customer records. Never map every new login to demo
  customer 1. Define how the owner claims existing demo data without resetting it.
- Protect orders, chat/history/SSE and future customer endpoints by server identity;
  protect admin APIs and pages by staff role. The shared demo password is not a role.
- Secure sessions, logout and state-changing requests, including CSRF protection.
  Keep any demo mode explicit and limited to local development.

**Implementation / PR split**
1. Add versioned PostgreSQL migrations, identity mapping and role/provisioning tests.
2. Add login/callback/logout, session/CSRF handling and authorization dependencies;
   replace fixed customer lookup across JSON, SSE and admin routes.
3. Add sign-in/account UI and update deployment variables, contracts and setup docs.

**Acceptance criteria**
- Two customers cannot read or mutate each other's orders, history, refunds or
  tickets, even with guessed IDs or reused conversation IDs; test JSON and SSE.
- Anonymous requests cannot use protected APIs; a customer cannot call staff APIs
  or access staff pages. Expired/logout sessions and forged roles are rejected.
- Upgrading a seeded PostgreSQL database preserves orders, history and refunds.
- Tests use fake identity responses and require no real credentials/network.

**Likely scope:** auth module, config, models/migrations, API dependencies, web, tests.
**Validation:** authentication/ownership/CSRF tests, PostgreSQL migration test and UI mocks.
