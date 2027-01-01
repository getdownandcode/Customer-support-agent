from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.types import TypeDecorator


def utc_now() -> datetime:
    return datetime.now(UTC)


class UTCDateTime(TypeDecorator[datetime]):
    """Require aware datetimes and preserve UTC even with the SQLite test adapter."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Any) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Datetime values must include a timezone")
        return value.astimezone(UTC)

    def process_result_value(self, value: datetime | None, dialect: Any) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)


class OrderStatus(StrEnum):
    PLACED = "placed"
    PREPARING = "preparing"
    ON_THE_WAY = "on_the_way"
    DELIVERED = "delivered"
    CANCELLED = "cancelled"


class RefundStatus(StrEnum):
    APPROVED = "approved"
    PENDING = "pending"
    REJECTED = "rejected"


class TicketStatus(StrEnum):
    OPEN = "open"
    CLOSED = "closed"


class IdentityRole(StrEnum):
    CUSTOMER = "customer"
    STAFF = "staff"


def enum_column(enum: type[StrEnum]) -> Enum:
    return Enum(enum, native_enum=False, create_constraint=True, values_callable=list)


class Base(DeclarativeBase):
    pass


class Customer(Base):
    __tablename__ = "customers"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))


class Identity(Base):
    __tablename__ = "identities"
    __table_args__ = (UniqueConstraint("issuer", "subject", name="unique_identity_issuer_subject"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    issuer: Mapped[str] = mapped_column(String(255))
    subject: Mapped[str] = mapped_column(String(255))
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"), index=True)
    role: Mapped[IdentityRole] = mapped_column(
        enum_column(IdentityRole),
        default=IdentityRole.CUSTOMER,
        server_default=IdentityRole.CUSTOMER.value,
    )
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utc_now, server_default=func.now()
    )


class AuthSession(Base):
    __tablename__ = "auth_sessions"

    id: Mapped[int] = mapped_column(primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    identity_id: Mapped[int] = mapped_column(
        ForeignKey("identities.id", ondelete="CASCADE"), index=True
    )
    csrf_token: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utc_now, server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime(), index=True)
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), default=None)


class AuthLoginState(Base):
    __tablename__ = "auth_login_states"

    id: Mapped[int] = mapped_column(primary_key=True)
    state_hash: Mapped[str] = mapped_column(String(64), unique=True)
    binding_hash: Mapped[str] = mapped_column(String(64))
    nonce: Mapped[str] = mapped_column(String(255))
    code_verifier: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utc_now, server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime(), index=True)
    consumed_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), default=None)


class Order(Base):
    __tablename__ = "orders"
    __table_args__ = (
        CheckConstraint("delivery_fee >= 0", name="order_delivery_fee_nonnegative"),
        CheckConstraint("total >= 0", name="order_total_nonnegative"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"), index=True)
    restaurant: Mapped[str] = mapped_column(String(160))
    status: Mapped[OrderStatus] = mapped_column(enum_column(OrderStatus))
    delivery_fee: Mapped[int]
    total: Mapped[int]
    placed_at: Mapped[datetime] = mapped_column(UTCDateTime())
    eta: Mapped[datetime] = mapped_column(UTCDateTime())
    delivered_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    items: Mapped[list["OrderItem"]] = relationship(
        cascade="all, delete-orphan", lazy="selectin", order_by="OrderItem.id"
    )


class OrderItem(Base):
    __tablename__ = "order_items"
    __table_args__ = (
        CheckConstraint("price >= 0", name="item_price_nonnegative"),
        CheckConstraint("qty > 0", name="item_qty_positive"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    name: Mapped[str] = mapped_column(String(160))
    price: Mapped[int]
    qty: Mapped[int] = mapped_column(default=1)


class Refund(Base):
    __tablename__ = "refunds"
    __table_args__ = (
        UniqueConstraint("order_id", name="one_refund_per_order"),
        CheckConstraint("amount >= 0", name="refund_amount_nonnegative"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    amount: Mapped[int]
    reason: Mapped[str] = mapped_column(String(40))
    status: Mapped[RefundStatus] = mapped_column(enum_column(RefundStatus))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)


class Ticket(Base):
    __tablename__ = "tickets"

    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"), index=True)
    order_id: Mapped[int | None] = mapped_column(ForeignKey("orders.id"), index=True)
    summary: Mapped[str] = mapped_column(Text)
    status: Mapped[TicketStatus] = mapped_column(
        enum_column(TicketStatus), default=TicketStatus.OPEN
    )
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)
    origin_conversation_id: Mapped[str | None] = mapped_column(String(64), index=True)
    origin_message_id: Mapped[int | None] = mapped_column(
        ForeignKey("messages.id", ondelete="SET NULL")
    )
    assigned_identity_id: Mapped[int | None] = mapped_column(
        ForeignKey("identities.id"), index=True
    )
    assigned_at: Mapped[datetime | None] = mapped_column(UTCDateTime())


class TicketMessage(Base):
    __tablename__ = "ticket_messages"
    __table_args__ = (
        CheckConstraint("author_type IN ('staff', 'customer')", name="ticket_message_author_valid"),
        CheckConstraint(
            "visibility IN ('public', 'private')", name="ticket_message_visibility_valid"
        ),
        CheckConstraint(
            "visibility = 'public' OR author_type = 'staff'", name="private_note_staff_only"
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    ticket_id: Mapped[int] = mapped_column(ForeignKey("tickets.id"), index=True)
    author_type: Mapped[str] = mapped_column(String(16))
    author_staff_id: Mapped[int | None] = mapped_column(ForeignKey("identities.id"))
    visibility: Mapped[str] = mapped_column(String(16))
    body: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[str] = mapped_column(String(64), index=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"), index=True)
    role: Mapped[str] = mapped_column(String(16))
    content: Mapped[str] = mapped_column(Text)
    meta_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)


class DocChunk(Base):
    __tablename__ = "doc_chunks"
    __table_args__ = (UniqueConstraint("source", "section", name="unique_policy_section"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    source: Mapped[str] = mapped_column(String(255))
    section: Mapped[str] = mapped_column(String(255))
    content: Mapped[str] = mapped_column(Text)
    embedding_model: Mapped[str] = mapped_column(String(160), default="gemini-embedding-001")
    embedding: Mapped[list[float]] = mapped_column(Vector(384).with_variant(JSON(), "sqlite"))


class RefundProposal(Base):
    __tablename__ = "refund_proposals"
    __table_args__ = (
        CheckConstraint(
            "status IN ('open', 'consumed', 'expired', 'stale')", name="proposal_status_valid"
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"), index=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    reason: Mapped[str] = mapped_column(String(40))
    item_ids_json: Mapped[list[int]] = mapped_column(JSON)
    evaluation_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    order_snapshot_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    explanation: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="open", server_default="open")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime(), index=True)
    confirmed_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    result_refund_id: Mapped[int | None] = mapped_column(ForeignKey("refunds.id"))
    result_ticket_id: Mapped[int | None] = mapped_column(ForeignKey("tickets.id"))
    result_json: Mapped[dict[str, Any] | None] = mapped_column(JSON)


class RequestEvent(Base):
    __tablename__ = "request_events"
    __table_args__ = (
        CheckConstraint(
            "(refund_id IS NOT NULL AND ticket_id IS NULL "
            "AND status IN ('pending', 'approved', 'rejected') "
            "AND kind IN ('created', 'reviewed')) "
            "OR (ticket_id IS NOT NULL AND refund_id IS NULL "
            "AND status IN ('open', 'closed') "
            "AND kind IN ('created', 'closed', 'reopened'))",
            name="request_event_target_valid",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    refund_id: Mapped[int | None] = mapped_column(ForeignKey("refunds.id"), index=True)
    ticket_id: Mapped[int | None] = mapped_column(ForeignKey("tickets.id"), index=True)
    kind: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16))
    customer_message: Mapped[str] = mapped_column(Text)
    private_note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)


class Notification(Base):
    """One customer-facing notice per durable source event and recipient."""

    __tablename__ = "notifications"
    __table_args__ = (
        UniqueConstraint("customer_id", "event_key", name="uq_notifications_recipient_event"),
        CheckConstraint(
            "(kind = 'refund_reviewed' AND request_kind = 'refund') OR "
            "(kind IN ('ticket_reply', 'ticket_resolved') AND request_kind = 'ticket')",
            name="notification_kind_matches_target",
        ),
        Index("ix_notifications_recipient_id", "customer_id", "id"),
        Index("ix_notifications_recipient_unread", "customer_id", "read_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id", ondelete="CASCADE"))
    event_key: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(20))
    request_kind: Mapped[str] = mapped_column(String(8))
    request_id: Mapped[int]
    message: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)
    read_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
