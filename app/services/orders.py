from typing import TypeGuard

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.db import session_scope
from app.models import Order, OrderStatus, Refund, RefundStatus, utc_now
from app.schemas import Result
from app.services.request_events import record_refund_event

_PG_INT_MAX = 2_147_483_647


class OrderNotFoundError(LookupError):
    """Missing and other-customer orders deliberately share the same error."""


def _is_valid_id(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= _PG_INT_MAX


def _get_owned_order(
    db: Session,
    customer_id: int,
    order_id: int,
    *,
    for_update: bool = False,
) -> Order | None:
    if not _is_valid_id(customer_id) or not _is_valid_id(order_id):
        return None
    stmt = (
        select(Order)
        .where(Order.id == order_id, Order.customer_id == customer_id)
        .options(selectinload(Order.items))
        .execution_options(populate_existing=True)
    )
    if for_update and db.get_bind().dialect.name == "postgresql":
        stmt = stmt.with_for_update()
    return db.scalar(stmt)


def list_orders(customer_id: int, *, session: Session | None = None) -> list[Order]:
    """Return this customer's orders, newest first, with items loaded."""
    if not _is_valid_id(customer_id):
        return []
    with session_scope(session) as db:
        stmt = (
            select(Order)
            .where(Order.customer_id == customer_id)
            .options(selectinload(Order.items))
            .order_by(Order.placed_at.desc(), Order.id.desc())
        )
        return list(db.scalars(stmt).all())


def get_order(customer_id: int, order_id: int, *, session: Session | None = None) -> Order:
    """Return only an owned order, or raise OrderNotFoundError."""
    with session_scope(session) as db:
        order = _get_owned_order(db, customer_id, order_id)
        if order is None:
            raise OrderNotFoundError("Order not found")
        return order


def _existing_refund_conflict(order: Order, existing_refund: Refund) -> Result:
    return Result(
        ok=False,
        message=(
            f"Order {order.id} already has a refund record (#{existing_refund.id}) "
            "and could not be cancelled automatically."
        ),
        data={
            "order_id": order.id,
            "existing_refund_id": existing_refund.id,
            "status": order.status.value,
        },
    )


def _cancellation_refusal(db: Session, order: Order) -> Result | None:
    if order.status != OrderStatus.PLACED:
        status = order.status.value
        if order.status == OrderStatus.CANCELLED:
            message = f"Order {order.id} is already cancelled."
        else:
            label = status.replace("_", " ")
            message = f"Order {order.id} cannot be cancelled because it is already {label}."
        return Result(ok=False, message=message, data={"order_id": order.id, "status": status})
    existing_refund = db.scalar(select(Refund).where(Refund.order_id == order.id))
    return _existing_refund_conflict(order, existing_refund) if existing_refund else None


def check_cancellation(
    customer_id: int,
    order_id: int,
    *,
    session: Session | None = None,
    for_update: bool = False,
) -> Result:
    """Read-only eligibility, shared with the locked cancellation execution."""
    with session_scope(session) as db:
        order = _get_owned_order(db, customer_id, order_id, for_update=for_update)
        if order is None:
            return Result(ok=False, message="Order not found.", data={})
        if refusal := _cancellation_refusal(db, order):
            return refusal
        return Result(
            ok=True,
            message=f"Order #{order.id} is eligible for cancellation with a full simulated "
            f"refund of ₹{order.total:,}.",
            data={
                "order_id": order.id,
                "amount": order.total,
                "status": order.status.value,
                "signature": {"outcome": "cancel", "amount": order.total},
            },
        )


def cancel_order(customer_id: int, order_id: int, *, session: Session | None = None) -> Result:
    """Atomically cancel a placed order and create its full approved refund."""
    with session_scope(session) as db:
        order = _get_owned_order(db, customer_id, order_id, for_update=True)
        if order is None:
            return Result(ok=False, message="Order not found.", data={})
        if refusal := _cancellation_refusal(db, order):
            return refusal

        refund = Refund(
            order_id=order.id,
            amount=order.total,
            reason="cancelled",
            status=RefundStatus.APPROVED,
            created_at=utc_now(),
        )
        try:
            with db.begin_nested():
                order.status = OrderStatus.CANCELLED
                db.add(refund)
                db.flush()
                record_refund_event(db, refund, created=True)
        except IntegrityError:
            existing_refund = db.scalar(select(Refund).where(Refund.order_id == order.id))
            if existing_refund is not None:
                return _existing_refund_conflict(order, existing_refund)
            raise

        return Result(
            ok=True,
            message=(
                f"Order {order.id} cancelled. A full refund of Rs {refund.amount} "
                "has been approved."
            ),
            data={
                "order_id": order.id,
                "refund_id": refund.id,
                "amount": refund.amount,
                "refund_status": refund.status.value,
            },
        )
