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


def record_ticket_event(session: Session, ticket: Ticket, *, created: bool = False) -> None:
    session.add(
        RequestEvent(
            ticket_id=ticket.id,
            kind="created" if created else "closed",
            status=ticket.status.value,
            customer_message="Support request opened." if created else "Support request resolved.",
            created_at=ticket.created_at if created else utc_now(),
        )
    )
    session.flush()
