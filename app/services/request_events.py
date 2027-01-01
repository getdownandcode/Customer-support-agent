"""Customer-safe event writes shared by every request mutation path."""

from sqlalchemy.orm import Session

from app.models import Refund, RequestEvent, Ticket, utc_now


def record_refund_event(session: Session, refund: Refund, *, created: bool = False) -> None:
    session.add(
        RequestEvent(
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
    )
    session.flush()


def record_ticket_event(
    session: Session, ticket: Ticket, *, created: bool = False, reopened: bool = False
) -> None:
    if created:
        kind, message, created_at = "created", "Support request opened.", ticket.created_at
    elif reopened:
        kind, message, created_at = "reopened", "Support request reopened.", utc_now()
    else:
        kind, message, created_at = "closed", "Support request resolved.", utc_now()
    session.add(
        RequestEvent(
            ticket_id=ticket.id,
            kind=kind,
            status=ticket.status.value,
            customer_message=message,
            created_at=created_at,
        )
    )
    session.flush()
