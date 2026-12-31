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
