"""Synthetic showcase fixtures; no credentials, provider calls or external effects."""

from datetime import timedelta
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Customer, Message, Order, OrderItem, OrderStatus, Refund, Ticket, utc_now
from app.services.refunds import request_refund
from app.services.tickets import add_staff_reply, close_ticket, create_ticket

# Stable, human-readable fixture keys. Order and item IDs always come from the database.
# Restaurant, status, minutes since order, minutes until ETA, item, item price in rupees.
ORDERS = (
    ("Demo · Dosa Corner", OrderStatus.PLACED, 2, 25, "Masala dosa", 190),
    ("Demo · Wrap House", OrderStatus.PREPARING, 12, 18, "Paneer wrap", 240),
    ("Demo · Biryani Box", OrderStatus.ON_THE_WAY, 90, -42, "Veg biryani", 290),
    ("Demo · Dumpling Club", OrderStatus.DELIVERED, 100, -65, "Momo sharing platter", 450),
    ("Demo · Bowl Kitchen", OrderStatus.DELIVERED, 130, -90, "Millet bowl", 180),
)


# Reserved marker names, scoped by customer_id in every lookup.
_NAMES = frozenset(row[0] for row in ORDERS)
_REFUNDS = (
    ("Demo · Dumpling Club", "damaged", "pending"),
    ("Demo · Bowl Kitchen", "wrong", "approved"),
)
_TICKETS = (
    (
        "Demo · Biryani Box",
        "Courier missed the entrance",
        "Demo support: We have shared the entrance directions with the courier.",
        False,
    ),
    (
        "Demo · Wrap House",
        "Explain the delivery fee",
        "Demo support: The Rs 40 fee applies because the item subtotal is below Rs 500.",
        True,
    ),
)


class ShowcaseConflict(ValueError):
    """The customer is not empty and does not have an intact fixture set."""


def _showcase_state(db: Session, customer_id: int) -> dict[str, int]:
    existing = db.execute(
        select(Order.restaurant, Order.id)
        .where(Order.customer_id == customer_id)
        .limit(len(ORDERS) + 1)
    ).all()
    if not existing:
        ticket = db.scalar(select(Ticket.id).where(Ticket.customer_id == customer_id).limit(1))
        # Every refund has an order FK: no customer orders also means no customer refunds.
        if ticket is not None:
            raise ShowcaseConflict("Existing requests prevent loading sample data.")
        return {}
    ids = dict(existing)
    if len(existing) != len(_NAMES) or set(ids) != _NAMES:
        raise ShowcaseConflict("Existing orders prevent loading sample data.")

    # Check immutable fixture keys, not mutable statuses, decisions or read/unread state.
    for name, reason, _status in _REFUNDS:
        if (
            db.scalar(
                select(Refund.id).where(Refund.order_id == ids[name], Refund.reason == reason)
            )
            is None
        ):
            raise ShowcaseConflict("Incomplete sample data; no records were changed.")
    for name, summary, _body, _closed in _TICKETS:
        if (
            db.scalar(
                select(Ticket.id)
                .where(
                    Ticket.customer_id == customer_id,
                    Ticket.order_id == ids[name],
                    Ticket.summary == summary,
                )
                .limit(1)
            )
            is None
        ):
            raise ShowcaseConflict("Incomplete sample data; no records were changed.")
    return ids


def showcase_eligible(db: Session, customer_id: int) -> bool:
    """Read-only hint; the POST repeats the check under its own row lock."""
    try:
        _showcase_state(db, customer_id)
    except ShowcaseConflict:
        return False
    return True


def populate_account(db: Session, customer_id: int) -> dict[str, int]:
    """Only an empty customer account can receive fixtures; never rewind prior actions."""
    customer = db.scalar(select(Customer.id).where(Customer.id == customer_id).with_for_update())
    if customer is None:
        raise ShowcaseConflict("Account is unavailable.")
    ids = _showcase_state(db, customer_id)
    if ids:
        return ids
    # A savepoint prevents partial seeding even if a caller catches a fixture error.
    with db.begin_nested():
        return create_fixtures(db, customer_id)


def create_fixtures(db: Session, customer_id: int) -> dict[str, int]:
    """Shared fixture creation for checked CLI and authenticated routes."""
    orders = []
    now = utc_now()
    for name, status, minutes_ago, eta_offset, dish, price in ORDERS:
        fee = 0 if price > 499 else 40
        eta = now + timedelta(minutes=eta_offset)
        orders.append(
            Order(
                customer_id=customer_id,
                restaurant=name,
                status=status,
                delivery_fee=fee,
                total=price + fee,
                placed_at=now - timedelta(minutes=minutes_ago),
                eta=eta,
                delivered_at=eta if status == OrderStatus.DELIVERED else None,
                items=[OrderItem(name=dish, price=price, qty=1)],
            )
        )
    db.add_all(orders)
    db.flush()

    by_name = {order.restaurant: order for order in orders}
    for name, reason, expected in _REFUNDS:
        order = by_name[name]
        result = request_refund(customer_id, order.id, reason, [order.items[0].id], session=db)
        if not result.ok or result.data.get("refund_status") != expected:
            raise ValueError(f"Could not create the {expected} simulated refund.")

    for name, summary, body, closed in _TICKETS:
        # A clearly fictional conversation gives staff realistic handoff context.
        conversation = f"demo-{uuid4().hex}"
        user_message = Message(
            customer_id=customer_id,
            conversation_id=conversation,
            role="user",
            content=f"Demo request for order #{by_name[name].id}: {summary}.",
        )
        db.add(user_message)
        db.flush()
        ticket = create_ticket(
            customer_id,
            summary,
            by_name[name].id,
            conversation_id=conversation,
            origin_message_id=user_message.id,
            session=db,
        )
        db.add(
            Message(
                customer_id=customer_id,
                conversation_id=conversation,
                role="assistant",
                content=f"Demo conversation: support ticket #{ticket.id} was opened.",
            )
        )
        if not add_staff_reply(ticket.id, body, session=db).ok:
            raise ValueError("Could not create the synthetic public reply.")
        if closed and not close_ticket(ticket.id, session=db).ok:
            raise ValueError("Could not close the synthetic fee ticket.")
    return {order.restaurant: order.id for order in orders}
