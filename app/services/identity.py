"""Verified identity mapping and explicit staff provisioning.

The later OIDC routes should call ``resolve_identity`` with issuer/subject values
taken only from a verified token. Provider/client role claims must be ignored.
Staff access is granted or revoked only through ``provision_identity`` /
``set_staff_access`` and the terminal provisioning script.
"""

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db import session_scope
from app.models import Customer, Identity, IdentityRole

_MAX_CLAIM_LENGTH = 255
_MAX_NAME_LENGTH = 120
_DEFAULT_NAME = "QuickBite customer"


class IdentityError(ValueError):
    """Base class for safe, user-facing provisioning/identity errors."""


class IdentityValidationError(IdentityError):
    """A claim or argument is missing or malformed."""


class IdentityNotFoundError(IdentityError, LookupError):
    """No provisioned identity matches the supplied issuer/subject."""


class CustomerNotFoundError(IdentityError, LookupError):
    """The requested existing customer does not exist."""


class IdentityRemappingError(IdentityError):
    """An already-bound identity cannot silently move to another customer."""


def _validated_claim(value: object, field: str) -> str:
    if (
        not isinstance(value, str)
        or not value
        or value != value.strip()
        or len(value) > _MAX_CLAIM_LENGTH
        or "\x00" in value
    ):
        raise IdentityValidationError(
            f"{field} must be a non-empty string of at most {_MAX_CLAIM_LENGTH} "
            "characters without surrounding whitespace or NUL bytes"
        )
    return value


def _customer_name(display_name: str | None) -> str:
    if display_name is None:
        return _DEFAULT_NAME
    if not isinstance(display_name, str) or "\x00" in display_name:
        raise IdentityValidationError("display_name must be a string without NUL bytes")
    cleaned = display_name.strip()
    return cleaned[:_MAX_NAME_LENGTH] if cleaned else _DEFAULT_NAME


def _find_identity(db: Session, issuer: str, subject: str) -> Identity | None:
    return db.scalar(select(Identity).where(Identity.issuer == issuer, Identity.subject == subject))


def resolve_identity(
    issuer: str,
    subject: str,
    *,
    display_name: str | None = None,
    session: Session | None = None,
) -> Identity:
    """Resolve a verified issuer/subject, creating a new customer on first login.

    Existing mappings are returned unchanged. New identities always get a fresh
    customer with the server-controlled customer role; provider/browser role
    fields are never consulted.
    """
    issuer = _validated_claim(issuer, "issuer")
    subject = _validated_claim(subject, "subject")
    name = _customer_name(display_name)
    with session_scope(session) as db:
        existing = _find_identity(db, issuer, subject)
        if existing is not None:
            return existing
        try:
            with db.begin_nested():
                customer = Customer(name=name)
                db.add(customer)
                db.flush()
                identity = Identity(
                    issuer=issuer,
                    subject=subject,
                    customer_id=customer.id,
                    role=IdentityRole.CUSTOMER,
                )
                db.add(identity)
                db.flush()
        except IntegrityError:
            # A concurrent login won the unique (issuer, subject) race. The
            # savepoint rollback removed our new customer, so no orphan remains.
            existing = _find_identity(db, issuer, subject)
            if existing is None:
                raise
            return existing
        return identity


def provision_identity(
    issuer: str,
    subject: str,
    *,
    customer_id: int,
    staff: bool | None = None,
    session: Session | None = None,
) -> Identity:
    """Explicitly link an identity to an existing customer, optionally setting staff.

    Linking an identity already bound to a different customer is refused. For an
    identity already bound to the same customer, omitting ``staff`` preserves its
    current role; an explicit boolean grants or revokes staff access.
    """
    issuer = _validated_claim(issuer, "issuer")
    subject = _validated_claim(subject, "subject")
    if (
        not isinstance(customer_id, int)
        or isinstance(customer_id, bool)
        or not 1 <= customer_id <= 2_147_483_647
    ):
        raise IdentityValidationError("customer_id must be a positive integer")
    if staff is not None and not isinstance(staff, bool):
        raise IdentityValidationError("staff must be true, false or omitted")
    with session_scope(session) as db:
        if db.get(Customer, customer_id) is None:
            raise CustomerNotFoundError(
                f"Customer {customer_id} does not exist; refusing to link identity"
            )
        existing = _find_identity(db, issuer, subject)
        if existing is None:
            role = IdentityRole.STAFF if staff else IdentityRole.CUSTOMER
            try:
                with db.begin_nested():
                    identity = Identity(
                        issuer=issuer,
                        subject=subject,
                        customer_id=customer_id,
                        role=role,
                    )
                    db.add(identity)
                    db.flush()
                return identity
            except IntegrityError:
                existing = _find_identity(db, issuer, subject)
                if existing is None:
                    raise
        if existing.customer_id != customer_id:
            raise IdentityRemappingError(
                f"Identity is already linked to customer {existing.customer_id}; "
                f"refusing to remap it to customer {customer_id}"
            )
        if staff is not None:
            role = IdentityRole.STAFF if staff else IdentityRole.CUSTOMER
            if existing.role != role:
                existing.role = role
                db.flush()
        return existing


def set_staff_access(
    issuer: str,
    subject: str,
    *,
    staff: bool,
    session: Session | None = None,
) -> Identity:
    """Grant or revoke staff role on an already-provisioned identity."""
    issuer = _validated_claim(issuer, "issuer")
    subject = _validated_claim(subject, "subject")
    if not isinstance(staff, bool):
        raise IdentityValidationError("staff must be true or false")
    with session_scope(session) as db:
        identity = _find_identity(db, issuer, subject)
        if identity is None:
            raise IdentityNotFoundError(
                "Identity is not provisioned; link it to a customer before changing staff access"
            )
        role = IdentityRole.STAFF if staff else IdentityRole.CUSTOMER
        if identity.role != role:
            identity.role = role
            db.flush()
        return identity
