from sqlalchemy.orm import Session

from app.schemas import RefundReason, Result


def request_refund(
    customer_id: int,
    order_id: int,
    reason: RefundReason | str,
    item_ids: list[int] | None = None,
    *,
    session: Session | None = None,
) -> Result:
    """Calculate eligibility, amount and approval in code, and persist atomically."""
    raise NotImplementedError("Phase 1 task A")


def review_refund(refund_id: int, decision: str, *, session: Session | None = None) -> Result:
    """Approve/reject a pending refund only. Local admin API, never an agent tool."""
    raise NotImplementedError("Phase 1 task A")
