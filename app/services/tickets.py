from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import session_scope
from app.models import Order, Ticket, TicketStatus, utc_now
from app.schemas import Result
from app.services.orders import OrderNotFoundError, _is_valid_id
from app.services.request_events import record_ticket_event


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
        record_ticket_event(db, ticket, created=True)
        return ticket


def close_ticket(ticket_id: int, *, session: Session | None = None) -> Result:
    """Internal staff operation; not exposed to customer APIs or model tools."""
    if not _is_valid_id(ticket_id):
        return Result(ok=False, message="Ticket not found.")
    with session_scope(session) as db:
        stmt = select(Ticket.id, Ticket.status).where(Ticket.id == ticket_id)
        if db.get_bind().dialect.name == "postgresql":
            stmt = stmt.with_for_update()
        current = db.execute(stmt).one_or_none()
        if current is None:
            return Result(ok=False, message="Ticket not found.")
        if current.status != TicketStatus.OPEN:
            return Result(
                ok=False, message="Ticket is already resolved.", data={"ticket_id": ticket_id}
            )
        ticket = db.get(Ticket, ticket_id)
        ticket.status = TicketStatus.CLOSED
        record_ticket_event(db, ticket)
        return Result(ok=True, message="Support request resolved.", data={"ticket_id": ticket.id})
