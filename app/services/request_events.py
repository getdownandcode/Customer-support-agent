"""Customer-safe event writes shared by every request mutation path."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Order, Refund, RequestEvent, Ticket, utc_now
from app.services.notifications import emit_notification


def record_refund_event(session: Session, refund: Refund, *, created: bool = False) -> None:
    event = RequestEvent(
        refund_id=refund.id,
        kind="created" if created else "reviewed",
        status=refund.status.value,
        customer_message=(
            "Refund request recorded. Refunds are simulated records, not bank payments."
            if created
            else f"Team review completed: {refund.status.value}."
        ),
        created_at=refund.created_at if created else utc_now(),
    )
    session.add(event)
    session.flush()
    if not created:
        customer_id = session.execute(
            select(Order.customer_id).where(Order.id == refund.order_id)
        ).scalar_one()
        emit_notification(
            session,
            customer_id=customer_id,
            event_key=f"request-event:{event.id}",
            kind="refund_reviewed",
            request_kind="refund",
            request_id=refund.id,
            message=f"Your refund request was {refund.status.value}.",
            created_at=event.created_at,
        )


def record_ticket_event(
    session: Session, ticket: Ticket, *, created: bool = False, reopened: bool = False
) -> None:
    if created:
        kind, message, created_at = "created", "Support request opened.", ticket.created_at
    elif reopened:
        kind, message, created_at = "reopened", "Support request reopened.", utc_now()
    else:
        kind, message, created_at = "closed", "Support request resolved.", utc_now()
    event = RequestEvent(
        ticket_id=ticket.id,
        kind=kind,
        status=ticket.status.value,
        customer_message=message,
        created_at=created_at,
    )
    session.add(event)
    session.flush()
    if kind == "closed":
        emit_notification(
            session,
            customer_id=ticket.customer_id,
            event_key=f"request-event:{event.id}",
            kind="ticket_resolved",
            request_kind="ticket",
            request_id=ticket.id,
            message=message,
            created_at=created_at,
        )
