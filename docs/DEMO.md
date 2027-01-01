# Present QuickBite with a fictional customer

The optional showcase gives one dedicated customer five meal orders, two simulated refunds, two support tickets, fictional originating conversations, public staff replies and three in-app notifications. No emails or payments are sent. It is a normal customer using the real services, not a separate stub UI.

## Prepare a rehearsal

**Signed-in showcase on hosted Preview:** optionally set `SHOWCASE_ENABLED=true` in its environment (default is false) only if you want signed-in users to load sample data. Sign in to an empty test account, open Orders, and choose **Load sample orders**. The app checks eligibility and creates the sample set in one transaction for that account only. The existing session and CSRF token are required. A second click does not reset data; existing ordinary orders or support requests and incomplete prior samples are refused. Order restaurants carry a reserved `Demo ·` label, support messages are explicitly fictional, and no external payments or emails occur. Disable the flag when no longer needed; existing samples are not deleted.

**Dedicated operator/local showcase:**

Use an already migrated, **disposable local or Preview database**, with the regular policy index and model configuration. Use the same database connection when starting the app. Do not run the destructive general-purpose seed command to refresh an existing environment.

```sh
DEMO_ID=$(uv run python -m scripts.showcase --prepare-customer) &&
  uv run python -m scripts.showcase --customer-id "$DEMO_ID"
```

The first command creates or finds a dedicated, non-login synthetic identity. The second checks that marker, writes the fixtures in one transaction, and prints the actual order numbers. It refuses other customers, allocates database IDs, and never resets the presentation on a second run.

- **Local:** with the usual database and policy configuration loaded, start the server on loopback with `DEMO_CUSTOMER_ID="$DEMO_ID" LOCAL_DEMO_MODE=1 uv run uvicorn app.main:app --host 127.0.0.1 --port 8000`. The default Compose app selects customer 1; do not use that session for presenting the showcase.
- **Hosted Preview:** keep normal OIDC authentication on and local demo mode off. In the *same isolated Preview database*, link an **unused, verified test** identity to the printed ID using `uv run python -m scripts.provision_identity link --issuer "$VERIFIED_ISSUER" --subject "$VERIFIED_TEST_SUBJECT" --customer-id "$DEMO_ID"` before its first login. Do not pass `--staff`. Never reassign your personal login or change the customer's ownership. Another customer should see none of these fixtures.
- **Fresh timing:** the ETAs are relative to the first setup. Provision a fresh disposable database close to the presentation if you need realistic live ETAs or want to repeat mutating actions. A rerun preserves history, read notifications, and prior decisions.

## A three-minute walkthrough

| Action (substitute the printed order number) | What to show |
| --- | --- |
| Ask “What’s happening with order #…?” for **Biryani Box**. | On the way; ETA was 42 minutes before setup. **Dosa Corner** is placed and **Wrap House** is preparing. |
| Open **Refunds & tickets**, filter to refunds, and select **Dumpling Club**. | The damaged platter's Rs 450 refund is pending review. The wrong millet bowl at **Bowl Kitchen** has an approved Rs 180 refund. Simulated approval is not a bank transfer. |
| Filter to support tickets. Open **Courier missed the entrance**, then **Explain the delivery fee**. | The first is open with a public courier update. The second has the fee explanation and a closed timeline. |
| Open the notification inbox. | Two reply notices and one resolution notice. Marking one read should lower the unread count. |
| Optional: ask to cancel the **Dosa Corner** order and answer **No** when prompted. | Demonstrate the confirmation step without changing the order. |

Record the order numbers, check filters are cleared and verify the app is signed in as the intended demo customer before presenting. If live chat is unavailable, say so; the order drawer, request details and notifications can still demonstrate the persisted scenarios.
