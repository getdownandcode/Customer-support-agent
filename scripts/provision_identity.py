"""Terminal-only identity provisioning for explicitly verified issuer/subject values."""

import argparse
import sys
from collections.abc import Sequence

from app.db import get_session_factory, init_db
from app.services.identity import (
    IdentityError,
    provision_identity,
    set_staff_access,
)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Link a verified identity to an existing customer or change staff access."
    )
    commands = parser.add_subparsers(dest="command", required=True)

    link = commands.add_parser("link", help="Link an identity to an existing customer")
    link.add_argument("--issuer", required=True)
    link.add_argument("--subject", required=True)
    link.add_argument("--customer-id", required=True, type=int)
    link.add_argument(
        "--staff",
        action="store_true",
        help="Grant staff access (new identities default to the customer role)",
    )

    grant = commands.add_parser("grant-staff", help="Grant staff access to an identity")
    grant.add_argument("--issuer", required=True)
    grant.add_argument("--subject", required=True)

    revoke = commands.add_parser("revoke-staff", help="Revoke staff access from an identity")
    revoke.add_argument("--issuer", required=True)
    revoke.add_argument("--subject", required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        init_db()
        with get_session_factory().begin() as session:
            if args.command == "link":
                identity = provision_identity(
                    args.issuer,
                    args.subject,
                    customer_id=args.customer_id,
                    staff=True if args.staff else None,
                    session=session,
                )
            elif args.command == "grant-staff":
                identity = set_staff_access(args.issuer, args.subject, staff=True, session=session)
            else:
                identity = set_staff_access(args.issuer, args.subject, staff=False, session=session)
    except IdentityError as error:
        print(f"Provisioning refused: {error}", file=sys.stderr)
        return 1
    except Exception as error:
        print(
            f"Provisioning failed ({type(error).__name__}); check database access "
            "and run the migration/preparation command first.",
            file=sys.stderr,
        )
        return 1
    print(
        f"Identity {identity.issuer}/{identity.subject} is linked to customer "
        f"{identity.customer_id} with role {identity.role.value}."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
