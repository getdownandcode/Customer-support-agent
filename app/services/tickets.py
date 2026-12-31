from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import session_scope
from app.models import Order, Ticket, TicketStatus, utc_now
from app.services.orders import OrderNotFoundError, _is_valid_id


def create_ticket(
    customer_id: int,
    summary: str,
    order_id: int | None = None,
    *,
    session: Session | None = None,
) -> Ticket:
    """Create an open ticket; validate ownership if an order is supplied."""
    if not isinstance(summary, str) or not summary.strip():
        raise ValueError("Ticket summary must not be empty")
    if not _is_valid_id(customer_id):
        if order_id is not None:
            raise OrderNotFoundError("Order not found")
        raise ValueError("Invalid customer ID")
    if order_id is not None and not _is_valid_id(order_id):
        raise OrderNotFoundError("Order not found")

    with session_scope(session) as db:
        if order_id is not None:
            owned_order_id = db.scalar(
                select(Order.id).where(Order.id == order_id, Order.customer_id == customer_id)
            )
            if owned_order_id is None:
                raise OrderNotFoundError("Order not found")

        ticket = Ticket(
            customer_id=customer_id,
            order_id=order_id,
            summary=summary.strip(),
            status=TicketStatus.OPEN,
            created_at=utc_now(),
        )
        db.add(ticket)
        db.flush()
        return ticket
