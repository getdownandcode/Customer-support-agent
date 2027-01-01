from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db import session_scope
from app.models import Order, OrderItem, OrderStatus, Refund, RefundStatus, utc_now
from app.schemas import RefundReason, Result
from app.services.orders import _get_owned_order, _is_valid_id
from app.services.request_events import record_refund_event
from app.services.tickets import create_ticket

REPORT_WINDOW = timedelta(hours=24)
LATE_THRESHOLD = timedelta(minutes=30)
COLD_FOOD_REFUND_AMOUNT = 50
AUTO_APPROVAL_LIMIT = 300

_ITEM_REASONS = frozenset({RefundReason.MISSING, RefundReason.WRONG, RefundReason.DAMAGED})
_VALID_DECISIONS = frozenset({RefundStatus.APPROVED.value, RefundStatus.REJECTED.value})


def _to_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Datetime values must include a timezone")
    return value.astimezone(UTC)


def _duplicate_handoff(
    db: Session,
    *,
    customer_id: int,
    order_id: int,
    reason: RefundReason,
    existing_refund: Refund,
) -> Result:
    ticket = create_ticket(
        customer_id=customer_id,
        order_id=order_id,
        summary=(
            f"Duplicate refund request for order {order_id} "
            f"(reason: {reason.value}; existing refund #{existing_refund.id} "
            f"is {existing_refund.status.value})."
        ),
        session=db,
    )
    return Result(
        ok=False,
        message=(
            f"Order {order_id} already has a refund record (#{existing_refund.id}, "
            f"{existing_refund.status.value}). Only one refund is allowed per order, "
            f"so ticket #{ticket.id} has been raised for our team."
        ),
        data={
            "order_id": order_id,
            "ticket_id": ticket.id,
            "handoff": True,
            "existing_refund_id": existing_refund.id,
            "reason": reason.value,
        },
    )


def _validate_item_ids(
    item_ids: list[int] | None,
    order: Order,
    *,
    required: bool,
) -> tuple[list[OrderItem] | None, str | None]:
    if item_ids is None:
        raw_ids: list[object] = []
    elif isinstance(item_ids, (list, tuple)):
        raw_ids = list(item_ids)
    else:
        return None, "item_ids must be a list of item IDs."

    if required and not raw_ids:
        return None, "Please select at least one item for this refund reason."

    if not raw_ids:
        return [], None

    seen: set[int] = set()
    items_by_id = {item.id: item for item in order.items}
    selected: list[OrderItem] = []

    for item_id in raw_ids:
        if not _is_valid_id(item_id):
            return None, "All item IDs must be valid positive integers."
        if item_id in seen:
            return None, f"Duplicate item ID {item_id} is not allowed."
        item = items_by_id.get(item_id)
        if item is None:
            return None, f"One or more selected items do not belong to order {order.id}."
        seen.add(item_id)
        selected.append(item)

    return selected, None


def _check_delivery_window(order: Order, now: datetime) -> Result | None:
    if order.delivered_at is None:
        return Result(
            ok=False,
            message=f"Delivery time is unavailable for order {order.id}.",
            data={"order_id": order.id},
        )
    if now - _to_utc(order.delivered_at) > REPORT_WINDOW:
        return Result(
            ok=False,
            message=f"Order {order.id} is outside the 24-hour refund report window.",
            data={"order_id": order.id},
        )
    return None


def _compute_refund_amount(
    order: Order,
    reason: RefundReason,
    item_ids: list[int] | None,
    now: datetime,
) -> tuple[int | None, Result | None]:
    if reason in _ITEM_REASONS or reason == RefundReason.COLD:
        if order.status != OrderStatus.DELIVERED:
            status_label = order.status.value.replace("_", " ")
            issue_label = "cold food" if reason == RefundReason.COLD else f"{reason.value} items"
            return None, Result(
                ok=False,
                message=(
                    f"Refunds for {issue_label} require a delivered order "
                    f"(order {order.id} is {status_label})."
                ),
                data={"order_id": order.id, "status": order.status.value},
            )
        window_error = _check_delivery_window(order, now)
        if window_error is not None:
            return None, window_error

        selected_items, error = _validate_item_ids(
            item_ids,
            order,
            required=reason in _ITEM_REASONS,
        )
        if error is not None or selected_items is None:
            return None, Result(
                ok=False,
                message=error or "Invalid item selection.",
                data={"order_id": order.id},
            )

        if reason == RefundReason.COLD:
            return COLD_FOOD_REFUND_AMOUNT, None

        amount = sum(item.price * item.qty for item in selected_items)
        if amount <= 0:
            return None, Result(
                ok=False,
                message=f"The selected items on order {order.id} have no refundable value.",
                data={"order_id": order.id},
            )
        return amount, None

    # RefundReason.LATE
    if order.status not in (OrderStatus.ON_THE_WAY, OrderStatus.DELIVERED):
        status_label = order.status.value.replace("_", " ")
        return None, Result(
            ok=False,
            message=(
                "Late refunds apply only to orders that are on the way or delivered "
                f"(order {order.id} is {status_label})."
            ),
            data={"order_id": order.id, "status": order.status.value},
        )
    if order.status == OrderStatus.DELIVERED:
        window_error = _check_delivery_window(order, now)
        if window_error is not None:
            return None, window_error
        delay = _to_utc(order.delivered_at) - _to_utc(order.eta)
    else:
        delay = now - _to_utc(order.eta)

    if delay <= LATE_THRESHOLD:
        return None, Result(
            ok=False,
            message=(
                f"Order {order.id} is not more than 30 minutes past its estimated delivery time."
            ),
            data={"order_id": order.id},
        )

    _, error = _validate_item_ids(item_ids, order, required=False)
    if error is not None:
        return None, Result(ok=False, message=error, data={"order_id": order.id})

    if order.delivery_fee <= 0:
        return None, Result(
            ok=False,
            message=(
                f"Order {order.id} had a Rs 0 delivery fee, so there is no delivery fee to refund."
            ),
            data={"order_id": order.id, "delivery_fee": 0},
        )
    return order.delivery_fee, None


@dataclass
class RefundEvaluation:
    outcome: str
    message: str
    amount: int | None = None
    refund_status: RefundStatus | None = None
    handoff_kind: str | None = None
    existing_refund: Refund | None = None
    refusal: Result | None = None

    def signature(self) -> dict:
        return {
            "outcome": self.outcome,
            "amount": self.amount,
            "refund_status": self.refund_status,
            "handoff_kind": self.handoff_kind,
            "existing_refund_id": self.existing_refund.id if self.existing_refund else None,
            "existing_refund_status": self.existing_refund.status if self.existing_refund else None,
        }


def _evaluate_refund(
    db: Session,
    *,
    order: Order,
    reason: RefundReason,
    item_ids: list[int] | None,
    now: datetime,
) -> RefundEvaluation:
    """Read-only rules shared by chat and guided confirmation."""
    existing = db.scalar(
        select(Refund).where(Refund.order_id == order.id).execution_options(populate_existing=True)
    )
    if existing is not None:
        return RefundEvaluation(
            "handoff",
            f"Order {order.id} already has refund #{existing.id} "
            f"({existing.status.value}). Our team can investigate via a support ticket.",
            handoff_kind="duplicate",
            existing_refund=existing,
        )
    if reason == RefundReason.NOT_ARRIVED:
        return RefundEvaluation(
            "handoff",
            f"Our team needs to investigate order {order.id} reported as never arrived.",
            handoff_kind="not_arrived",
        )
    amount, refusal = _compute_refund_amount(order, reason, item_ids, now)
    if refusal is not None or amount is None:
        return RefundEvaluation("ineligible", refusal.message, refusal=refusal)
    status = RefundStatus.APPROVED if amount <= AUTO_APPROVAL_LIMIT else RefundStatus.PENDING
    message = (
        f"Refund of Rs {amount} is eligible for automatic approval."
        if status == RefundStatus.APPROVED
        else f"Refund of Rs {amount} requires team review (amounts above Rs {AUTO_APPROVAL_LIMIT})."
    )
    return RefundEvaluation("eligible", message, amount=amount, refund_status=status)


def _execute_refund(
    db: Session,
    *,
    order: Order,
    reason: RefundReason,
    evaluation: RefundEvaluation,
    now: datetime,
) -> Result:
    """Execute an evaluation under the caller's order lock; never commit."""
    if evaluation.outcome == "ineligible":
        return evaluation.refusal
    if evaluation.handoff_kind == "duplicate":
        return _duplicate_handoff(
            db,
            customer_id=order.customer_id,
            order_id=order.id,
            reason=reason,
            existing_refund=evaluation.existing_refund,
        )
    if evaluation.handoff_kind == "not_arrived":
        ticket = create_ticket(
            customer_id=order.customer_id,
            order_id=order.id,
            summary=f"Order {order.id} reported as never arrived.",
            session=db,
        )
        return Result(
            ok=False,
            message=(
                f"Order {order.id} reported as never arrived. "
                f"Ticket #{ticket.id} has been raised for our team to investigate."
            ),
            data={
                "order_id": order.id,
                "ticket_id": ticket.id,
                "handoff": True,
                "reason": reason.value,
            },
        )
    refund = Refund(
        order_id=order.id,
        amount=evaluation.amount,
        reason=reason.value,
        status=evaluation.refund_status,
        created_at=now,
    )
    with db.begin_nested():
        db.add(refund)
        db.flush()
        record_refund_event(db, refund, created=True)
    message = (
        f"Refund of Rs {refund.amount} for order {order.id} has been approved."
        if refund.status == RefundStatus.APPROVED
        else f"Refund request of Rs {refund.amount} for order {order.id} is pending team review "
        f"(amounts above Rs {AUTO_APPROVAL_LIMIT} require manual approval)."
    )
    return Result(
        ok=True,
        message=message,
        data={
            "order_id": order.id,
            "refund_id": refund.id,
            "amount": refund.amount,
            "refund_status": refund.status.value,
            "reason": refund.reason,
        },
    )


def request_refund(
    customer_id: int,
    order_id: int,
    reason: RefundReason | str,
    item_ids: list[int] | None = None,
    *,
    session: Session | None = None,
) -> Result:
    """Calculate eligibility, amount and approval in code, and persist atomically."""
    now = _to_utc(utc_now())
    with session_scope(session) as db:
        order = _get_owned_order(db, customer_id, order_id, for_update=True)
        if order is None:
            return Result(ok=False, message="Order not found.", data={})
        if not isinstance(reason, str):
            return Result(
                ok=False, message="Unsupported refund reason.", data={"order_id": order.id}
            )
        try:
            reason = RefundReason(reason)
        except ValueError:
            return Result(
                ok=False,
                message=f"Unsupported refund reason: {reason}.",
                data={"order_id": order.id},
            )
        evaluation = _evaluate_refund(db, order=order, reason=reason, item_ids=item_ids, now=now)
        try:
            return _execute_refund(db, order=order, reason=reason, evaluation=evaluation, now=now)
        except IntegrityError:
            existing = db.scalar(select(Refund).where(Refund.order_id == order.id))
            if existing is None:
                raise
            return _duplicate_handoff(
                db,
                customer_id=customer_id,
                order_id=order.id,
                reason=reason,
                existing_refund=existing,
            )


def review_refund(refund_id: int, decision: str, *, session: Session | None = None) -> Result:
    """Approve/reject a pending refund only. Local admin API, never an agent tool."""
    if not isinstance(decision, str) or decision not in _VALID_DECISIONS:
        return Result(
            ok=False,
            message="Decision must be 'approved' or 'rejected'.",
            data={},
        )
    if not _is_valid_id(refund_id):
        return Result(ok=False, message="Refund not found.", data={})

    with session_scope(session) as db:
        stmt = (
            select(Refund).where(Refund.id == refund_id).execution_options(populate_existing=True)
        )
        if db.get_bind().dialect.name == "postgresql":
            stmt = stmt.with_for_update()
        refund = db.scalar(stmt)
        if refund is None:
            return Result(ok=False, message="Refund not found.", data={})

        if refund.status != RefundStatus.PENDING:
            return Result(
                ok=False,
                message=(
                    f"Refund #{refund.id} is already {refund.status.value} and cannot be changed."
                ),
                data={
                    "order_id": refund.order_id,
                    "refund_id": refund.id,
                    "refund_status": refund.status.value,
                },
            )

        refund.status = RefundStatus(decision)
        db.flush()
        record_refund_event(db, refund)
        return Result(
            ok=True,
            message=(
                f"Refund #{refund.id} for order {refund.order_id} has been {refund.status.value}."
            ),
            data={
                "order_id": refund.order_id,
                "refund_id": refund.id,
                "amount": refund.amount,
                "refund_status": refund.status.value,
            },
        )
