import argparse
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session

from app.db import get_session_factory, init_db
from app.models import (
    Customer,
    Identity,
    Message,
    Order,
    OrderItem,
    OrderStatus,
    Refund,
    RefundProposal,
    RequestEvent,
    Ticket,
)


def _sync_customer_sequence(session: Session) -> None:
    connection = session.connection()
    if connection.dialect.name != "postgresql":
        return
    schema = (connection.get_execution_options().get("schema_translate_map") or {}).get(None)
    if schema is None:
        schema = connection.execute(text("SELECT current_schema()")).scalar_one()
        if schema is None:
            raise RuntimeError(
                "Refusing to synchronize customer sequence: PostgreSQL search_path has no active "
                "schema."
            )
    preparer = connection.dialect.identifier_preparer
    table_ref = f"{preparer.quote(schema)}.{preparer.quote('customers')}"
    # Serialize against concurrent inserts/updates/deletes before inspecting MAX(id)
    # and sequence state so allocated IDs can never collide with new rows.
    connection.execute(text(f"LOCK TABLE {table_ref} IN SHARE ROW EXCLUSIVE MODE"))
    sequence = connection.execute(
        text("SELECT pg_get_serial_sequence(:table_name, 'id')"),
        {"table_name": table_ref},
    ).scalar_one()
    if sequence is None:
        raise RuntimeError(
            "Refusing to guess customer ID allocation: customers.id has no owned sequence."
        )
    seq_schema, seq_name = connection.execute(
        text(
            "SELECT n.nspname, c.relname "
            "FROM pg_class c "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE c.oid = CAST(:sequence AS regclass)"
        ),
        {"sequence": sequence},
    ).one()
    seq_ref = f"{preparer.quote(seq_schema)}.{preparer.quote(seq_name)}"
    last_value, is_called = connection.execute(
        text(f"SELECT last_value, is_called FROM {seq_ref}")
    ).one()
    next_value = last_value if not is_called else last_value + 1
    max_id = connection.execute(text(f"SELECT MAX(id) FROM {table_ref}")).scalar_one()
    # Advance forward only; never rewind a sequence that is already ahead.
    if max_id is None or max_id < 1:
        if next_value < 1:
            connection.execute(
                text("SELECT setval(CAST(:sequence AS regclass), 1, false)"),
                {"sequence": sequence},
            )
    elif next_value <= max_id:
        connection.execute(
            text("SELECT setval(CAST(:sequence AS regclass), :value, true)"),
            {"sequence": sequence, "value": max_id},
        )


def seed_data(session: Session, *, now: datetime | None = None) -> None:
    """Reset demo operational data; preserve separately ingested policy chunks."""
    reference = datetime.now(UTC) if now is None else now
    if reference.tzinfo is None or reference.utcoffset() is None:
        raise ValueError("Seed time must include a timezone")
    reference = reference.astimezone(UTC)
    for model in (
        Message,
        RefundProposal,
        RequestEvent,
        Ticket,
        Refund,
        OrderItem,
        Order,
        Identity,
        Customer,
    ):
        session.execute(delete(model))
    session.add_all([Customer(id=1, name="Aarav"), Customer(id=2, name="Meera")])
    session.flush()
    _sync_customer_sequence(session)

    def order(
        order_id: int,
        customer: int,
        state: OrderStatus,
        placed: timedelta,
        eta: timedelta,
        items: list[tuple[int, str, int]],
        delivered: timedelta | None = None,
    ) -> Order:
        subtotal = sum(price for _, _, price in items)
        fee = 0 if subtotal > 499 else 40
        return Order(
            id=order_id,
            customer_id=customer,
            restaurant="QuickBite Kitchen",
            status=state,
            delivery_fee=fee,
            total=subtotal + fee,
            placed_at=reference + placed,
            eta=reference + eta,
            delivered_at=reference + delivered if delivered is not None else None,
            items=[OrderItem(id=key, name=name, price=price, qty=1) for key, name, price in items],
        )

    session.add_all(
        [
            order(
                1001,
                1,
                OrderStatus.ON_THE_WAY,
                timedelta(minutes=-90),
                timedelta(minutes=-40),
                [(10011, "Veg biryani", 280), (10012, "Lime soda", 60)],
            ),
            order(
                1002,
                1,
                OrderStatus.PREPARING,
                timedelta(minutes=-12),
                timedelta(minutes=25),
                [(10021, "Paneer wrap", 260)],
            ),
            order(
                1003,
                1,
                OrderStatus.PLACED,
                timedelta(minutes=-2),
                timedelta(minutes=35),
                [(10031, "Masala dosa", 210)],
            ),
            order(
                1004,
                1,
                OrderStatus.DELIVERED,
                timedelta(hours=-2),
                timedelta(minutes=-65),
                [(10041, "Garlic bread", 180), (10042, "Paneer pizza", 450)],
                timedelta(hours=-1),
            ),
            order(
                1005,
                1,
                OrderStatus.DELIVERED,
                timedelta(days=-3, hours=-1),
                timedelta(days=-3, minutes=-5),
                [(10051, "Thali", 280)],
                timedelta(days=-3),
            ),
            order(
                2001,
                2,
                OrderStatus.DELIVERED,
                timedelta(hours=-3),
                timedelta(hours=-2),
                [(20011, "Meera's meal", 350)],
                timedelta(hours=-2),
            ),
        ]
    )
    session.flush()


def main() -> None:
    parser = argparse.ArgumentParser(description="Reset QuickBite demo data relative to now")
    parser.add_argument("--if-empty", action="store_true", help="Keep an existing demo unchanged")
    args = parser.parse_args()
    init_db()
    with get_session_factory().begin() as session:
        if args.if_empty and session.scalar(select(Customer.id).limit(1)) is not None:
            print("Demo data already exists; left unchanged.")
            return
        seed_data(session)
    print("Seeded 2 customers and 6 orders; cleared operational history, tickets and refunds.")


if __name__ == "__main__":
    main()
