from sqlalchemy.orm import Session

from app.models import Order
from app.schemas import Result


class OrderNotFoundError(LookupError):
    """Missing and other-customer orders deliberately share the same error."""


def list_orders(customer_id: int, *, session: Session | None = None) -> list[Order]:
    """Return this customer's orders, newest first, with items loaded."""
    raise NotImplementedError("Phase 1 task A")


def get_order(customer_id: int, order_id: int, *, session: Session | None = None) -> Order:
    """Return only an owned order, or raise OrderNotFoundError."""
    raise NotImplementedError("Phase 1 task A")


def cancel_order(customer_id: int, order_id: int, *, session: Session | None = None) -> Result:
    """Atomically cancel a placed order and create its full approved refund."""
    raise NotImplementedError("Phase 1 task A")
