"""Provision an isolated, fictional customer for QuickBite presentations."""

import argparse
import sys

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_session_factory
from app.models import Customer, Identity, IdentityRole, Order
from app.services.identity import resolve_identity
from app.services.showcase import ORDERS, create_fixtures

ISSUER = "https://showcase.quickbite.invalid"
SUBJECT = "presentation-v1"
NAME = "QuickBite Demo (fictional)"


def prepare_customer(db: Session) -> int:
    """An unresolvable issuer marks a fresh customer, never a real login."""
    return resolve_identity(ISSUER, SUBJECT, display_name=NAME, session=db).customer_id


def populate(db: Session, customer_id: int) -> dict[str, int]:
    target = db.scalar(
        select(Customer)
        .join(Identity)
        .where(
            Customer.id == customer_id,
            Customer.name == NAME,
            Identity.issuer == ISSUER,
            Identity.subject == SUBJECT,
            Identity.role == IdentityRole.CUSTOMER,
        )
        .with_for_update()
    )
    if target is None:
        raise ValueError("Refusing: target is not the dedicated synthetic customer.")
    names = {row[0] for row in ORDERS}
    existing = db.execute(
        select(Order.restaurant, Order.id).where(
            Order.customer_id == customer_id, Order.restaurant.in_(names)
        )
    ).all()
    if existing:
        if len(existing) != len(names) or set(dict(existing)) != names:
            raise ValueError("Incomplete or duplicate showcase fixtures; refusing to overwrite.")
        return dict(existing)  # Never rewind a presenter’s changes.
    return create_fixtures(db, customer_id)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--prepare-customer", action="store_true", help="Get or create the demo ID")
    mode.add_argument("--customer-id", type=int, help="Populate only the marked demo customer")
    args = parser.parse_args()
    try:
        with get_session_factory().begin() as db:
            if args.prepare_customer:
                output = str(prepare_customer(db))
            else:
                orders = populate(db, args.customer_id)
                output = "\n".join(f"Order #{orders[row[0]]}: {row[0]}" for row in ORDERS)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1
    except Exception as exc:
        # Do not print connection URLs or SQL parameters from a database error.
        print(
            f"Showcase setup failed ({type(exc).__name__}); transaction rolled back.",
            file=sys.stderr,
        )
        return 1
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
