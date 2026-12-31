from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
from sqlalchemy import Engine, create_engine, event, func, inspect, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.models import (
    Base,
    Order,
    OrderItem,
    OrderStatus,
    Refund,
    RefundStatus,
    Ticket,
    TicketStatus,
)
from app.schemas import RefundReason
from app.services.orders import OrderNotFoundError, cancel_order, get_order, list_orders
from app.services.refunds import request_refund, review_refund
from app.services.tickets import create_ticket
from scripts.seed import seed_data


def _make_order(
    session: Session,
    *,
    order_id: int,
    customer_id: int = 1,
    status: OrderStatus,
    placed_at,
    eta,
    delivered_at=None,
    delivery_fee: int = 40,
    items: list[tuple[int, str, int, int]],
) -> Order:
    subtotal = sum(price * qty for _, _, price, qty in items)
    order = Order(
        id=order_id,
        customer_id=customer_id,
        restaurant="QuickBite Test Kitchen",
        status=status,
        delivery_fee=delivery_fee,
        total=subtotal + delivery_fee,
        placed_at=placed_at,
        eta=eta,
        delivered_at=delivered_at,
        items=[
            OrderItem(id=item_id, name=name, price=price, qty=qty)
            for item_id, name, price, qty in items
        ],
    )
    session.add(order)
    session.flush()
    return order


def _freeze_clock(monkeypatch, now) -> None:
    monkeypatch.setattr("app.services.refunds.utc_now", lambda: now)


# ---------------------------------------------------------------------------
# Order listing and lookup
# ---------------------------------------------------------------------------


def test_list_orders_scoped_newest_first_with_items_loaded(session: Session):
    orders = list_orders(1, session=session)
    assert [order.id for order in orders] == [1003, 1002, 1001, 1004, 1005]
    assert all(order.customer_id == 1 for order in orders)
    assert all("items" not in inspect(order).unloaded for order in orders)
    assert [item.id for item in orders[3].items] == [10041, 10042]


def test_list_orders_tie_breaks_by_id_descending(session: Session, reference_time):
    _make_order(
        session,
        order_id=9001,
        status=OrderStatus.PLACED,
        placed_at=reference_time,
        eta=reference_time + timedelta(minutes=30),
        items=[(90011, "Dosa", 150, 1)],
    )
    _make_order(
        session,
        order_id=9002,
        status=OrderStatus.PLACED,
        placed_at=reference_time,
        eta=reference_time + timedelta(minutes=30),
        items=[(90021, "Idli", 100, 1)],
    )
    orders = list_orders(1, session=session)
    assert [order.id for order in orders[:2]] == [9002, 9001]


def test_list_orders_owned_session_returns_detached_orders_with_items(
    monkeypatch, engine: Engine, session: Session
):
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr("app.db.get_session_factory", lambda: factory)
    orders = list_orders(1)
    assert [order.id for order in orders] == [1003, 1002, 1001, 1004, 1005]
    assert [item.price for item in orders[3].items] == [180, 450]


@pytest.mark.parametrize("customer_id", [999, 0, -1, True, False, "1", 1.5, 10**20, None])
def test_list_orders_unknown_or_malformed_customer_returns_empty(session: Session, customer_id):
    assert list_orders(customer_id, session=session) == []


def test_get_order_returns_owned_order_with_items(session: Session):
    order = get_order(1, 1004, session=session)
    assert order.id == 1004
    assert order.customer_id == 1
    assert "items" not in inspect(order).unloaded
    assert [item.id for item in order.items] == [10041, 10042]


@pytest.mark.parametrize("order_id", [2001, 9999, 0, -1, True, "1004", 1.5, 10**20, None])
def test_get_order_rejects_other_customer_missing_and_malformed_ids(session: Session, order_id):
    with pytest.raises(OrderNotFoundError) as exc_info:
        get_order(1, order_id, session=session)
    assert str(exc_info.value) == "Order not found"


def test_get_order_rejects_malformed_customer_id(session: Session):
    with pytest.raises(OrderNotFoundError, match="^Order not found$"):
        get_order("1", 1004, session=session)


# ---------------------------------------------------------------------------
# Cancellation
# ---------------------------------------------------------------------------


def test_cancel_placed_order_creates_full_approved_refund(session: Session):
    result = cancel_order(1, 1003, session=session)
    assert result.ok is True
    assert result.data["order_id"] == 1003
    assert result.data["amount"] == 250
    assert result.data["refund_status"] == "approved"
    assert isinstance(result.data["refund_id"], int)

    order = session.get(Order, 1003)
    refund = session.get(Refund, result.data["refund_id"])
    assert order.status == OrderStatus.CANCELLED
    assert refund.order_id == 1003
    assert refund.amount == 250
    assert refund.reason == "cancelled"
    assert refund.status == RefundStatus.APPROVED


def test_cancel_placed_order_above_300_is_still_auto_approved(session: Session, reference_time):
    _make_order(
        session,
        order_id=3001,
        status=OrderStatus.PLACED,
        placed_at=reference_time - timedelta(minutes=1),
        eta=reference_time + timedelta(minutes=30),
        delivery_fee=0,
        items=[(30011, "Family combo", 650, 1)],
    )
    result = cancel_order(1, 3001, session=session)
    assert result.ok is True
    assert result.data["amount"] == 650
    assert result.data["refund_status"] == "approved"
    assert session.get(Order, 3001).status == OrderStatus.CANCELLED


@pytest.mark.parametrize("order_id", [1001, 1002, 1004, 1005])
def test_cancel_non_placed_orders_rejected(session: Session, order_id: int):
    before = session.get(Order, order_id).status
    result = cancel_order(1, order_id, session=session)
    assert result.ok is False
    assert session.get(Order, order_id).status == before
    assert session.scalar(select(func.count()).select_from(Refund)) == 0


def test_cancel_already_cancelled_order_rejected(session: Session):
    first = cancel_order(1, 1003, session=session)
    assert first.ok is True
    second = cancel_order(1, 1003, session=session)
    assert second.ok is False
    assert second.data["status"] == "cancelled"
    assert session.scalar(select(func.count()).select_from(Refund)) == 1


@pytest.mark.parametrize("order_id", [2001, 9999, 0, -5, True, "1003", 10**20])
def test_cancel_other_customer_missing_or_malformed_does_not_leak_or_mutate(
    session: Session, order_id
):
    result = cancel_order(1, order_id, session=session)
    assert result.ok is False
    assert result.message == "Order not found."
    assert result.data == {}
    assert session.get(Order, 2001).status == OrderStatus.DELIVERED
    assert session.scalar(select(func.count()).select_from(Refund)) == 0
    assert session.scalar(select(func.count()).select_from(Ticket)) == 0


def test_cancel_order_with_existing_refund_is_not_half_applied(session: Session):
    session.add(
        Refund(order_id=1003, amount=50, reason="cold", status=RefundStatus.APPROVED),
    )
    session.flush()
    result = cancel_order(1, 1003, session=session)
    assert result.ok is False
    assert session.get(Order, 1003).status == OrderStatus.PLACED
    assert session.scalar(select(func.count()).select_from(Refund)) == 1


def _hide_first_refund_lookup(monkeypatch, session: Session) -> None:
    """Simulate a TOCTOU race so the real unique constraint fires during flush."""
    original_scalar = session.scalar
    hidden = False

    def racing_scalar(statement, *args, **kwargs):
        nonlocal hidden
        if not hidden and "refunds" in str(statement).lower():
            hidden = True
            return None
        return original_scalar(statement, *args, **kwargs)

    monkeypatch.setattr(session, "scalar", racing_scalar)


def test_cancel_order_rolls_back_status_on_unique_constraint_race(monkeypatch, session: Session):
    session.add(Refund(order_id=1003, amount=50, reason="cold", status=RefundStatus.APPROVED))
    session.flush()
    _hide_first_refund_lookup(monkeypatch, session)

    result = cancel_order(1, 1003, session=session)
    assert result.ok is False
    assert result.data["order_id"] == 1003
    assert result.data["status"] == "placed"
    assert session.get(Order, 1003).status == OrderStatus.PLACED
    assert session.scalar(select(func.count()).select_from(Refund)) == 1


def test_injected_session_changes_are_not_committed_by_services(
    monkeypatch, engine: Engine, session: Session, reference_time
):
    _freeze_clock(monkeypatch, reference_time)
    if engine.dialect.name == "postgresql":
        cancel_res = cancel_order(1, 1003, session=session)
        refund_res = request_refund(1, 1004, "cold", session=session)
        assert cancel_res.ok is True
        assert refund_res.ok is True
        session.rollback()
        with Session(engine, expire_on_commit=False) as check:
            assert check.get(Order, 1003).status == OrderStatus.PLACED
            assert check.scalar(select(func.count()).select_from(Refund)) == 0
        return

    # SQLite's default pysqlite driver auto-commits on SAVEPOINT unless
    # isolation_level=None and an explicit BEGIN listener are installed
    # (see SQLAlchemy's pysqlite savepoint documentation).
    tx_engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )

    @event.listens_for(tx_engine, "connect")
    def _configure_sqlite(dbapi_connection, _record):
        dbapi_connection.isolation_level = None
        dbapi_connection.execute("PRAGMA foreign_keys=ON")

    @event.listens_for(tx_engine, "begin")
    def _emit_begin(connection):
        connection.exec_driver_sql("BEGIN")

    Base.metadata.create_all(tx_engine)
    try:
        with Session(tx_engine, expire_on_commit=False) as tx_session:
            seed_data(tx_session, now=reference_time)
            tx_session.commit()
            assert cancel_order(1, 1003, session=tx_session).ok is True
            assert request_refund(1, 1004, "cold", session=tx_session).ok is True
            tx_session.rollback()
        with Session(tx_engine, expire_on_commit=False) as check:
            assert check.get(Order, 1003).status == OrderStatus.PLACED
            assert check.scalar(select(func.count()).select_from(Refund)) == 0
    finally:
        tx_engine.dispose()


# ---------------------------------------------------------------------------
# Refund rules: item issues, cold, late, thresholds, boundaries
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "reason",
    [RefundReason.MISSING, RefundReason.WRONG, RefundReason.DAMAGED, "missing", "wrong"],
)
def test_item_refund_under_threshold_auto_approved(
    monkeypatch, session: Session, reference_time, reason
):
    _freeze_clock(monkeypatch, reference_time)
    result = request_refund(1, 1004, reason, [10041], session=session)
    assert result.ok is True
    assert result.data["order_id"] == 1004
    assert result.data["amount"] == 180
    assert result.data["refund_status"] == "approved"
    refund = session.get(Refund, result.data["refund_id"])
    assert refund.status == RefundStatus.APPROVED
    assert refund.amount == 180


def test_item_refund_above_threshold_is_pending(monkeypatch, session: Session, reference_time):
    _freeze_clock(monkeypatch, reference_time)
    result = request_refund(1, 1004, RefundReason.WRONG, [10042], session=session)
    assert result.ok is True
    assert result.data["amount"] == 450
    assert result.data["refund_status"] == "pending"


def test_multiple_item_ids_sum_full_line_totals(monkeypatch, session: Session, reference_time):
    _freeze_clock(monkeypatch, reference_time)
    result = request_refund(1, 1004, RefundReason.DAMAGED, [10041, 10042], session=session)
    assert result.ok is True
    assert result.data["amount"] == 630
    assert result.data["refund_status"] == "pending"


@pytest.mark.parametrize(
    ("unit_price", "qty", "expected_amount", "expected_status"),
    [
        (100, 3, 300, "approved"),
        (300, 1, 300, "approved"),
        (301, 1, 301, "pending"),
        (151, 2, 302, "pending"),
    ],
)
def test_item_refund_quantity_and_300_threshold_boundaries(
    monkeypatch,
    session: Session,
    reference_time,
    unit_price: int,
    qty: int,
    expected_amount: int,
    expected_status: str,
):
    _freeze_clock(monkeypatch, reference_time)
    _make_order(
        session,
        order_id=4001,
        status=OrderStatus.DELIVERED,
        placed_at=reference_time - timedelta(hours=2),
        eta=reference_time - timedelta(hours=1),
        delivered_at=reference_time - timedelta(hours=1),
        items=[(40011, "Combo", unit_price, qty)],
    )
    result = request_refund(1, 4001, "missing", [40011], session=session)
    assert result.ok is True
    assert result.data["amount"] == expected_amount
    assert result.data["refund_status"] == expected_status


def test_item_refund_rejects_zero_value_item(monkeypatch, session: Session, reference_time):
    _freeze_clock(monkeypatch, reference_time)
    _make_order(
        session,
        order_id=4002,
        status=OrderStatus.DELIVERED,
        placed_at=reference_time - timedelta(hours=2),
        eta=reference_time - timedelta(hours=1),
        delivered_at=reference_time - timedelta(hours=1),
        items=[(40021, "Free chutney", 0, 1)],
    )
    result = request_refund(1, 4002, "missing", [40021], session=session)
    assert result.ok is False
    assert session.scalar(select(func.count()).select_from(Refund)) == 0


@pytest.mark.parametrize(
    "bad_items",
    [
        None,
        [],
        [10041, 10041],
        [99999],
        [10051],  # another order of customer 1
        [20011],  # customer 2's item
        [10041, 20011],
        "10041",
        10041,
        [True],
        ["10041"],
        [1.5],
        [-1],
        [0],
        [10**20],
        {10041: 1},
    ],
)
def test_item_refund_rejects_missing_duplicate_foreign_and_malformed_item_ids(
    monkeypatch, session: Session, reference_time, bad_items
):
    _freeze_clock(monkeypatch, reference_time)
    result = request_refund(1, 1004, "wrong", bad_items, session=session)
    assert result.ok is False
    assert "2001" not in result.message
    assert "Meera" not in result.message
    assert session.scalar(select(func.count()).select_from(Refund)) == 0


def test_cold_food_refund_is_flat_50_approved(monkeypatch, session: Session, reference_time):
    _freeze_clock(monkeypatch, reference_time)
    result = request_refund(1, 1004, RefundReason.COLD, session=session)
    assert result.ok is True
    assert result.data["amount"] == 50
    assert result.data["refund_status"] == "approved"


def test_cold_food_accepts_valid_item_id_and_rejects_foreign_item_id(
    monkeypatch, session: Session, reference_time
):
    _freeze_clock(monkeypatch, reference_time)
    bad = request_refund(1, 1004, "cold", [20011], session=session)
    assert bad.ok is False
    good = request_refund(1, 1004, "cold", [10041], session=session)
    assert good.ok is True
    assert good.data["amount"] == 50


@pytest.mark.parametrize("reason", ["missing", "wrong", "damaged", "cold"])
@pytest.mark.parametrize("order_id", [1001, 1002, 1003])
def test_item_and_cold_refunds_require_delivered_order(
    monkeypatch, session: Session, reference_time, reason: str, order_id: int
):
    _freeze_clock(monkeypatch, reference_time)
    result = request_refund(1, order_id, reason, [10011], session=session)
    assert result.ok is False
    assert session.scalar(select(func.count()).select_from(Refund)) == 0


@pytest.mark.parametrize(
    ("reason", "item_ids", "expected_amount"),
    [
        ("missing", [50011], 180),
        ("cold", None, 50),
        ("late", None, 40),
    ],
)
def test_24_hour_report_window_exact_boundary(
    monkeypatch,
    session: Session,
    reference_time,
    reason: str,
    item_ids: list[int] | None,
    expected_amount: int,
):
    delivered_at = reference_time - timedelta(hours=24)
    _make_order(
        session,
        order_id=5001,
        status=OrderStatus.DELIVERED,
        placed_at=delivered_at - timedelta(hours=2),
        eta=delivered_at - timedelta(minutes=45),
        delivered_at=delivered_at,
        delivery_fee=40,
        items=[(50011, "Paneer roll", 180, 1)],
    )

    _freeze_clock(monkeypatch, reference_time + timedelta(microseconds=1))
    too_late = request_refund(1, 5001, reason, item_ids, session=session)
    assert too_late.ok is False
    assert "24-hour" in too_late.message

    _freeze_clock(monkeypatch, reference_time)
    exact = request_refund(1, 5001, reason, item_ids, session=session)
    assert exact.ok is True
    assert exact.data["amount"] == expected_amount
    assert exact.data["refund_status"] == "approved"


def test_seeded_expired_order_1005_rejected_for_item_cold_and_late(
    monkeypatch, session: Session, reference_time
):
    _freeze_clock(monkeypatch, reference_time)
    for reason, items in [("missing", [10051]), ("cold", None), ("late", None)]:
        result = request_refund(1, 1005, reason, items, session=session)
        assert result.ok is False
        assert "24-hour" in result.message
    assert session.scalar(select(func.count()).select_from(Refund)) == 0


def test_late_refund_on_the_way_seeded_1001_refunds_delivery_fee(
    monkeypatch, session: Session, reference_time
):
    _freeze_clock(monkeypatch, reference_time)
    result = request_refund(1, 1001, RefundReason.LATE, session=session)
    assert result.ok is True
    assert result.data["amount"] == 40
    assert result.data["refund_status"] == "approved"


def test_late_refund_on_the_way_ignores_24_hour_window(
    monkeypatch, session: Session, reference_time
):
    _freeze_clock(monkeypatch, reference_time)
    _make_order(
        session,
        order_id=5002,
        status=OrderStatus.ON_THE_WAY,
        placed_at=reference_time - timedelta(hours=30),
        eta=reference_time - timedelta(hours=29),
        delivery_fee=40,
        items=[(50021, "Meals", 200, 1)],
    )
    result = request_refund(1, 5002, "late", session=session)
    assert result.ok is True
    assert result.data["amount"] == 40


def test_late_refund_30_minute_boundary_on_the_way(monkeypatch, session: Session, reference_time):
    eta = reference_time - timedelta(minutes=30)
    _make_order(
        session,
        order_id=5003,
        status=OrderStatus.ON_THE_WAY,
        placed_at=eta - timedelta(minutes=30),
        eta=eta,
        delivery_fee=40,
        items=[(50031, "Noodles", 200, 1)],
    )

    _freeze_clock(monkeypatch, reference_time)
    exact = request_refund(1, 5003, "late", session=session)
    assert exact.ok is False

    _freeze_clock(monkeypatch, reference_time + timedelta(microseconds=1))
    over = request_refund(1, 5003, "late", session=session)
    assert over.ok is True
    assert over.data["amount"] == 40


def test_late_refund_30_minute_boundary_delivered_uses_delivered_at(
    monkeypatch, session: Session, reference_time
):
    _freeze_clock(monkeypatch, reference_time)
    eta = reference_time - timedelta(hours=2)
    _make_order(
        session,
        order_id=5004,
        status=OrderStatus.DELIVERED,
        placed_at=eta - timedelta(minutes=30),
        eta=eta,
        delivered_at=eta + timedelta(minutes=30),
        delivery_fee=40,
        items=[(50041, "Pasta", 220, 1)],
    )
    # Even though now - eta is 2 hours, delivered_at - eta is exactly 30 min.
    not_late = request_refund(1, 5004, "late", session=session)
    assert not_late.ok is False

    _make_order(
        session,
        order_id=5005,
        status=OrderStatus.DELIVERED,
        placed_at=eta - timedelta(minutes=30),
        eta=eta,
        delivered_at=eta + timedelta(minutes=30, microseconds=1),
        delivery_fee=40,
        items=[(50051, "Pasta", 220, 1)],
    )
    late = request_refund(1, 5005, "late", session=session)
    assert late.ok is True
    assert late.data["amount"] == 40


def test_late_refund_with_zero_delivery_fee_is_refused(
    monkeypatch, session: Session, reference_time
):
    _freeze_clock(monkeypatch, reference_time)
    _make_order(
        session,
        order_id=5006,
        status=OrderStatus.ON_THE_WAY,
        placed_at=reference_time - timedelta(hours=2),
        eta=reference_time - timedelta(minutes=45),
        delivery_fee=0,
        items=[(50061, "Feast box", 600, 1)],
    )
    result = request_refund(1, 5006, "late", session=session)
    assert result.ok is False
    assert "Rs 0" in result.message
    assert result.data["delivery_fee"] == 0
    assert session.scalar(select(func.count()).select_from(Refund)) == 0


@pytest.mark.parametrize(
    "status", [OrderStatus.PLACED, OrderStatus.PREPARING, OrderStatus.CANCELLED]
)
def test_late_refund_rejects_placed_preparing_and_cancelled(
    monkeypatch, session: Session, reference_time, status: OrderStatus
):
    _freeze_clock(monkeypatch, reference_time)
    _make_order(
        session,
        order_id=5007,
        status=status,
        placed_at=reference_time - timedelta(hours=3),
        eta=reference_time - timedelta(hours=2),
        delivery_fee=40,
        items=[(50071, "Burger", 200, 1)],
    )
    result = request_refund(1, 5007, "late", session=session)
    assert result.ok is False
    assert session.scalar(select(func.count()).select_from(Refund)) == 0


# ---------------------------------------------------------------------------
# Human handoffs: not_arrived and duplicate requests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("order_id", [1001, 1002, 1003, 1004, 1005])
def test_not_arrived_always_hands_off_including_after_24_hours(
    monkeypatch, session: Session, reference_time, order_id: int
):
    _freeze_clock(monkeypatch, reference_time)
    result = request_refund(1, order_id, RefundReason.NOT_ARRIVED, session=session)
    assert result.ok is False
    assert result.data["handoff"] is True
    assert result.data["order_id"] == order_id
    ticket = session.get(Ticket, result.data["ticket_id"])
    assert ticket.customer_id == 1
    assert ticket.order_id == order_id
    assert ticket.status == TicketStatus.OPEN
    assert session.scalar(select(func.count()).select_from(Refund)) == 0


def test_not_arrived_hands_off_even_with_extra_item_ids(
    monkeypatch, session: Session, reference_time
):
    _freeze_clock(monkeypatch, reference_time)
    result = request_refund(1, 1004, "not_arrived", [99999], session=session)
    assert result.ok is False
    assert result.data["handoff"] is True
    assert isinstance(result.data["ticket_id"], int)


def test_duplicate_refund_after_approved_pending_rejected_and_cancel_hands_off(
    monkeypatch, session: Session, reference_time
):
    _freeze_clock(monkeypatch, reference_time)

    # After approved refund
    first = request_refund(1, 1004, "cold", session=session)
    assert first.ok is True
    dup_approved = request_refund(1, 1004, "wrong", [10041], session=session)
    assert dup_approved.ok is False
    assert dup_approved.data["handoff"] is True
    assert session.get(Ticket, dup_approved.data["ticket_id"]).order_id == 1004

    # After rejected refund
    _make_order(
        session,
        order_id=6001,
        status=OrderStatus.DELIVERED,
        placed_at=reference_time - timedelta(hours=2),
        eta=reference_time - timedelta(hours=1),
        delivered_at=reference_time - timedelta(hours=1),
        items=[(60011, "Cake", 450, 1)],
    )
    pending = request_refund(1, 6001, "damaged", [60011], session=session)
    assert pending.ok is True
    assert pending.data["refund_status"] == "pending"

    dup_pending = request_refund(1, 6001, "cold", session=session)
    assert dup_pending.ok is False
    assert dup_pending.data["handoff"] is True

    rejected = review_refund(pending.data["refund_id"], "rejected", session=session)
    assert rejected.ok is True
    assert rejected.data["refund_status"] == "rejected"

    dup_rejected = request_refund(1, 6001, "cold", session=session)
    assert dup_rejected.ok is False
    assert dup_rejected.data["handoff"] is True

    # Cancellation counts as a refund
    cancelled = cancel_order(1, 1003, session=session)
    assert cancelled.ok is True
    dup_cancel = request_refund(1, 1003, "not_arrived", session=session)
    assert dup_cancel.ok is False
    assert dup_cancel.data["handoff"] is True


@pytest.mark.parametrize("order_id", [2001, 9999, 0, -1, True, "1004", 10**20])
def test_refund_other_customer_missing_or_malformed_does_not_leak_or_mutate(
    monkeypatch, session: Session, reference_time, order_id
):
    _freeze_clock(monkeypatch, reference_time)
    result = request_refund(1, order_id, "cold", session=session)
    assert result.ok is False
    assert result.message == "Order not found."
    assert result.data == {}
    assert session.scalar(select(func.count()).select_from(Refund)) == 0
    assert session.scalar(select(func.count()).select_from(Ticket)) == 0


@pytest.mark.parametrize("reason", ["invalid", "", None, 123, "COLD"])
def test_refund_rejects_invalid_reason(monkeypatch, session: Session, reference_time, reason):
    _freeze_clock(monkeypatch, reference_time)
    result = request_refund(1, 1004, reason, session=session)
    assert result.ok is False
    assert session.scalar(select(func.count()).select_from(Refund)) == 0


def test_refund_integrity_error_recovers_as_duplicate_handoff(
    monkeypatch, session: Session, reference_time
):
    _freeze_clock(monkeypatch, reference_time)
    session.add(Refund(order_id=1004, amount=50, reason="cold", status=RefundStatus.APPROVED))
    session.flush()
    _hide_first_refund_lookup(monkeypatch, session)

    result = request_refund(1, 1004, "wrong", [10041], session=session)
    assert result.ok is False
    assert result.data["handoff"] is True
    assert session.get(Ticket, result.data["ticket_id"]).order_id == 1004
    assert session.scalar(select(func.count()).select_from(Refund)) == 1


# ---------------------------------------------------------------------------
# Admin refund review
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("decision", ["approved", "rejected", RefundStatus.APPROVED])
def test_review_refund_updates_pending_refund_only(
    monkeypatch, session: Session, reference_time, decision
):
    _freeze_clock(monkeypatch, reference_time)
    created = request_refund(1, 1004, "wrong", [10042], session=session)
    refund_id = created.data["refund_id"]
    assert created.data["refund_status"] == "pending"

    reviewed = review_refund(refund_id, decision, session=session)
    expected = decision.value if isinstance(decision, RefundStatus) else decision
    assert reviewed.ok is True
    assert reviewed.data["refund_status"] == expected
    assert session.get(Refund, refund_id).status == RefundStatus(expected)

    again = review_refund(refund_id, "rejected", session=session)
    assert again.ok is False
    assert session.get(Refund, refund_id).status == RefundStatus(expected)


def test_review_refund_rejects_already_approved_refund(
    monkeypatch, session: Session, reference_time
):
    _freeze_clock(monkeypatch, reference_time)
    created = request_refund(1, 1004, "cold", session=session)
    result = review_refund(created.data["refund_id"], "rejected", session=session)
    assert result.ok is False
    assert session.get(Refund, created.data["refund_id"]).status == RefundStatus.APPROVED


@pytest.mark.parametrize("decision", ["pending", "APPROVED", " approved", "", None, 123, True])
def test_review_refund_rejects_invalid_decision(
    monkeypatch, session: Session, reference_time, decision
):
    _freeze_clock(monkeypatch, reference_time)
    created = request_refund(1, 1004, "wrong", [10042], session=session)
    result = review_refund(created.data["refund_id"], decision, session=session)
    assert result.ok is False
    assert session.get(Refund, created.data["refund_id"]).status == RefundStatus.PENDING


@pytest.mark.parametrize("refund_id", [9999, 0, -1, True, "1", 10**20, None])
def test_review_refund_rejects_missing_or_malformed_id(session: Session, refund_id):
    result = review_refund(refund_id, "approved", session=session)
    assert result.ok is False
    assert result.message == "Refund not found."


# ---------------------------------------------------------------------------
# Ticket creation
# ---------------------------------------------------------------------------


def test_create_ticket_with_and_without_order(session: Session):
    general = create_ticket(1, "  Need help with a coupon  ", session=session)
    assert general.customer_id == 1
    assert general.order_id is None
    assert general.summary == "Need help with a coupon"
    assert general.status == TicketStatus.OPEN

    linked = create_ticket(1, "Order issue", order_id=1004, session=session)
    assert linked.order_id == 1004
    assert linked.status == TicketStatus.OPEN


@pytest.mark.parametrize("order_id", [2001, 9999, 0, -1, True, "1004", 10**20])
def test_create_ticket_rejects_other_customer_missing_and_malformed_order_id(
    session: Session, order_id
):
    with pytest.raises(OrderNotFoundError, match="^Order not found$"):
        create_ticket(1, "Trying to attach another order", order_id=order_id, session=session)
    assert session.scalar(select(func.count()).select_from(Ticket)) == 0


@pytest.mark.parametrize("summary", ["", "   ", "\n\t", None, 123])
def test_create_ticket_rejects_blank_or_invalid_summary(session: Session, summary):
    with pytest.raises(ValueError, match="summary"):
        create_ticket(1, summary, session=session)


def test_create_ticket_rejects_malformed_customer_id(session: Session):
    with pytest.raises(ValueError, match="customer ID"):
        create_ticket("1", "General issue", session=session)
    with pytest.raises(OrderNotFoundError, match="^Order not found$"):
        create_ticket("1", "Order issue", order_id=1004, session=session)


# ---------------------------------------------------------------------------
# PostgreSQL concurrency and locking
# ---------------------------------------------------------------------------


def _require_postgres(engine: Engine) -> None:
    if engine.dialect.name != "postgresql":
        pytest.skip("PostgreSQL locking test requires QUICKBITE_TEST_DATABASE_URL")


def test_postgres_concurrent_cancel_order_only_succeeds_once(engine: Engine, session: Session):
    _require_postgres(engine)
    barrier = Barrier(2)

    def attempt():
        with Session(engine, expire_on_commit=False) as db:
            barrier.wait(timeout=5)
            result = cancel_order(1, 1003, session=db)
            db.commit()
            return result

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: attempt(), range(2)))

    assert sum(1 for r in results if r.ok) == 1
    assert sum(1 for r in results if not r.ok) == 1
    session.expire_all()
    assert session.get(Order, 1003).status == OrderStatus.CANCELLED
    assert session.scalar(select(func.count()).select_from(Refund)) == 1


def test_postgres_concurrent_refund_requests_create_one_refund_and_one_handoff(
    engine: Engine, session: Session
):
    _require_postgres(engine)
    barrier = Barrier(2)

    def attempt():
        with Session(engine, expire_on_commit=False) as db:
            barrier.wait(timeout=5)
            result = request_refund(1, 1004, "cold", session=db)
            db.commit()
            return result

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: attempt(), range(2)))

    successes = [r for r in results if r.ok]
    handoffs = [r for r in results if not r.ok]
    assert len(successes) == 1
    assert len(handoffs) == 1
    assert handoffs[0].data["handoff"] is True
    session.expire_all()
    assert session.scalar(select(func.count()).select_from(Refund)) == 1
    assert session.scalar(select(func.count()).select_from(Ticket)) == 1


def test_postgres_concurrent_cancel_and_not_arrived_never_half_applied(
    engine: Engine, session: Session
):
    _require_postgres(engine)
    barrier = Barrier(2)

    def do_cancel():
        with Session(engine, expire_on_commit=False) as db:
            barrier.wait(timeout=5)
            result = cancel_order(1, 1003, session=db)
            db.commit()
            return result

    def do_not_arrived():
        with Session(engine, expire_on_commit=False) as db:
            barrier.wait(timeout=5)
            result = request_refund(1, 1003, "not_arrived", session=db)
            db.commit()
            return result

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(do_cancel)
        f2 = pool.submit(do_not_arrived)
        cancel_res = f1.result()
        refund_res = f2.result()

    assert cancel_res.ok is True
    assert refund_res.ok is False
    assert refund_res.data["handoff"] is True
    session.expire_all()
    assert session.get(Order, 1003).status == OrderStatus.CANCELLED
    assert session.scalar(select(func.count()).select_from(Refund)) == 1
    assert session.scalar(select(func.count()).select_from(Ticket)) == 1


def test_postgres_concurrent_review_refund_only_succeeds_once(engine: Engine, session: Session):
    _require_postgres(engine)
    created = request_refund(1, 1004, "wrong", [10042], session=session)
    refund_id = created.data["refund_id"]
    session.commit()

    barrier = Barrier(2)

    def attempt(decision: str):
        with Session(engine, expire_on_commit=False) as db:
            barrier.wait(timeout=5)
            result = review_refund(refund_id, decision, session=db)
            db.commit()
            return result

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(attempt, "approved")
        f2 = pool.submit(attempt, "rejected")
        results = [f1.result(), f2.result()]

    winners = [r for r in results if r.ok]
    losers = [r for r in results if not r.ok]
    assert len(winners) == 1
    assert len(losers) == 1
    session.expire_all()
    assert session.get(Refund, refund_id).status == RefundStatus(winners[0].data["refund_status"])
