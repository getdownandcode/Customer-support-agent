# Product spec

## User
A customer of QuickBite. No login: the app uses demo customer `id=1`.

## Features
1. Policy questions answered from docs/policies/, with the source file and section.
2. List orders and check order status.
3. Cancel an order.
4. Request a refund.
5. Raise a ticket or ask for a human.
6. Admin page to approve or reject pending refunds.
7. Chat history that survives a page reload.

## Business rules (enforced in code)
| Case | Rule |
|---|---|
| Cancel | Only while status is `placed`. Full refund. |
| Missing, wrong or damaged item | Refund that item's price. |
| Cold food | Flat Rs 50. |
| Late by more than 30 min | Refund the delivery fee. |
| Order never arrived | Always goes to a human. |
| Report window | Within 24 hours of delivery. |
| Auto approval | Rs 300 or less. Above that is `pending`. |
| Duplicates | One refund per order. A second request goes to a human. |

## Agent behaviour
- Ask a short follow-up if the order or item is unclear. "My last order" means the newest one.
- Confirm before cancelling or refunding.
- If the docs don't cover it, say so and offer a ticket.
- Politely decline off-topic questions.

## UI
- Chat page with the demo customer's orders in a side panel.
- Clickable samples: "Where's my order?", "Cancel my latest order", "I got the wrong item", "My food arrived cold", "Why was I charged a delivery fee?", "My coupon didn't work".
- Each reply shows its sources and any action taken.
- `/admin` lists pending refunds and open tickets. Local demo only, no auth.

## Out of scope
Login, payments, multiple restaurants' dashboards, live maps, voice.

## Customer request tracking (QB-003)

Signed-in customers can read their own refunds and support tickets in **Your
requests**, filter by type/status, load more results and open a reloadable detail
link. Each card shows its order (or general support), reason, amount for refunds,
status and creation time. Details show the recorded creation, review and closure
events. Times are stored in UTC and displayed in the customer's local time.
Closed tickets are labeled **Resolved**. Existing records have limited history;
unknown earlier review/closure times are never invented. Refunds are simulated
records and do not confirm a bank payment. Staff notes never appear in these views.
Ticket details also show public replies from the support team and let the customer
reply on their own ticket.

## Human support inbox (QB-004)

Staff have an inbox with status and assignment filters, a thread view with the
originating conversation and order context, atomic claim/assignment, public
replies, private notes, resolve/reopen and an optional clearly labeled
AI-generated summary. Legacy tickets show that their original conversation is
unavailable. Only staff can assign, note, resolve or reopen; customers can read and
reply only to their own threads and never receive private notes. Summary outages
leave the inbox usable, and staff messages or generated summaries never authorize
refunds or count as customer confirmation.

## In-app notifications (QB-005)

Customers see an unread badge for refund decisions, public support replies and resolved tickets. A notification opens the corresponding request, and marking it read persists across reloads. Hidden tabs stop polling. The panel is in-app only: no email, system push or private staff notes.
