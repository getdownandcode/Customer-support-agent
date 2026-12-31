from sqlalchemy.orm import Session

from app.models import Ticket


def create_ticket(
    customer_id: int,
    summary: str,
    order_id: int | None = None,
    *,
    session: Session | None = None,
) -> Ticket:
    """Create an open ticket; validate ownership if an order is supplied."""
    raise NotImplementedError("Phase 1 task A")
