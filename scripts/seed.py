import argparse
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session

from app.db import get_session_factory, init_db
from app.models import Customer, Identity, Message, Order, OrderItem, OrderStatus, Refund, Ticket


def _sync_customer_sequence(session: Session) -> None:
    connection = session.connection()
    if connection.dialect.name != "postgresql":
        return
    schema = (connection.get_execution_options().get("schema_translate_map") or {}).get(None)
    preparer = connection.dialect.identifier_preparer
    if schema is None:
        table_ref = preparer.quote("customers")
    else:
        table_ref = f"{preparer.quote(schema)}.{preparer.quote('customers')}"
    max_id = session.scalar(select(func.max(Customer.id)))
    if max_id is None:
        session.execute(
            text(
                "SELECT setval(CAST(pg_get_serial_sequence(:table_name, 'id') AS regclass), "
                "1, false)"
            ),
            {"table_name": table_ref},
        )
    else:
        session.execute(
            text(
                "SELECT setval(CAST(pg_get_serial_sequence(:table_name, 'id') AS regclass), "
                ":value, true)"
            ),
            {"table_name": table_ref, "value": max_id},
        )


def seed_data(session: Session, *, now: datetime | None = None) -> None:
    """Reset demo operational data; preserve separately ingested policy chunks."""
    reference = datetime.now(UTC) if now is None else now
    if reference.tzinfo is None or reference.utcoffset() is None:
        raise ValueError("Seed time must include a timezone")
    reference = reference.astimezone(UTC)
    for model in (Message, Ticket, Refund, OrderItem, Order, Identity, Customer):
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
