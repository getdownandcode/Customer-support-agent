"""Read-only, customer-scoped request tracking; no provider calls."""

import base64
import json
from datetime import UTC, datetime

from sqlalchemy import Integer, String, and_, cast, literal, or_, select, union_all
from sqlalchemy.orm import Session

from app.db import session_scope
from app.models import Order, Refund, RequestEvent, Ticket, TicketMessage
from app.schemas import (
    PublicTicketReply,
    RequestDetail,
    RequestEventOut,
    RequestPage,
    RequestSummary,
)
from app.services.orders import _is_valid_id


class RequestNotFoundError(LookupError):
    pass


class InvalidCursorError(ValueError):
    pass


def _read_cursor(cursor: str, kind: str | None, status: str | None) -> tuple[datetime, str, int]:
    try:
        if len(cursor) > 512:
            raise ValueError
        data = json.loads(base64.b64decode(cursor, altchars=b"-_", validate=True))
        if not isinstance(data, list) or len(data) != 6:
            raise ValueError
        version, timestamp, request_kind, request_id, saved_kind, saved_status = data
        if (
            version != 1
            or request_kind not in ("refund", "ticket")
            or not _is_valid_id(request_id)
            or saved_kind != kind
            or saved_status != status
        ):
            raise ValueError
        created_at = datetime.fromisoformat(timestamp)
        if created_at.utcoffset() is None:
            raise ValueError
        return created_at.astimezone(UTC), request_kind, request_id
    except (ValueError, TypeError, UnicodeError, OverflowError):
        raise InvalidCursorError("Invalid request cursor. Refresh the list.") from None


def list_requests(
    customer_id: int,
    *,
    limit: int = 20,
    cursor: str | None = None,
    kind: str | None = None,
    status: str | None = None,
    session: Session | None = None,
) -> RequestPage:
    if type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError("Page size must be between 1 and 50.")
    if kind not in (None, "refund", "ticket") or status not in (
        None,
        "pending",
        "approved",
        "rejected",
        "open",
        "closed",
    ):
        raise ValueError("Invalid request filter.")
    boundary = _read_cursor(cursor, kind, status) if cursor else None
    if not _is_valid_id(customer_id):
        return RequestPage(items=[], next_cursor=None)
    with session_scope(session) as db:
        # A single union statement gives both request types the same database snapshot.
        refunds = (
            select(
                literal("refund").label("kind"),
                Refund.id,
                Refund.order_id,
                Refund.amount,
                Refund.reason,
                cast(Refund.status, String).label("status"),
                Refund.created_at,
            )
            .join(Order, Order.id == Refund.order_id)
            .where(Order.customer_id == customer_id)
        )
        tickets = select(
            literal("ticket").label("kind"),
            Ticket.id,
            Ticket.order_id,
            cast(literal(None), Integer).label("amount"),
            Ticket.summary.label("reason"),
            cast(Ticket.status, String).label("status"),
            Ticket.created_at,
        ).where(Ticket.customer_id == customer_id)
        rows = union_all(refunds, tickets).subquery()
        stmt = select(rows)
        if kind:
            stmt = stmt.where(rows.c.kind == kind)
        if status:
            stmt = stmt.where(rows.c.status == status)
        if boundary:
            created_at, request_kind, request_id = boundary
            stmt = stmt.where(
                or_(
                    rows.c.created_at < created_at,
                    and_(rows.c.created_at == created_at, rows.c.kind < request_kind),
                    and_(
                        rows.c.created_at == created_at,
                        rows.c.kind == request_kind,
                        rows.c.id < request_id,
                    ),
                )
            )
        stmt = stmt.order_by(rows.c.created_at.desc(), rows.c.kind.desc(), rows.c.id.desc())
        results = [RequestSummary(**row) for row in db.execute(stmt.limit(limit + 1)).mappings()]
        next_cursor = None
        if len(results) > limit:
            last = results[limit - 1]
            data = [1, last.created_at.isoformat(), last.kind, last.id, kind, status]
            next_cursor = base64.urlsafe_b64encode(json.dumps(data).encode()).decode()
        return RequestPage(items=results[:limit], next_cursor=next_cursor)


def get_request(
    customer_id: int, kind: str, request_id: int, *, session: Session | None = None
) -> RequestDetail:
    if (
        not _is_valid_id(customer_id)
        or not _is_valid_id(request_id)
        or kind not in ("refund", "ticket")
    ):
        raise RequestNotFoundError("Request not found.")
    with session_scope(session) as db:
        model = Refund if kind == "refund" else Ticket
        public = [
            model.id,
            model.order_id,
            Refund.amount if kind == "refund" else literal(None).label("amount"),
            Refund.reason if kind == "refund" else Ticket.summary.label("reason"),
            model.status,
            model.created_at,
        ]
        event_fields = [
            RequestEvent.id.label("event_id"),
            RequestEvent.kind.label("event_kind"),
            RequestEvent.status.label("event_status"),
            RequestEvent.customer_message,
            RequestEvent.created_at.label("event_created_at"),
        ]
        stmt = select(*public, *event_fields).select_from(model)
        if kind == "refund":
            stmt = (
                stmt.join(Order, Order.id == Refund.order_id)
                .where(Order.customer_id == customer_id, Refund.id == request_id)
                .outerjoin(RequestEvent, RequestEvent.refund_id == Refund.id)
            )
        else:
            stmt = stmt.where(Ticket.customer_id == customer_id, Ticket.id == request_id).outerjoin(
                RequestEvent, RequestEvent.ticket_id == Ticket.id
            )
        # Column snapshots avoid stale ORM instances without overwriting caller-owned edits.
        rows = db.execute(stmt.order_by(RequestEvent.id)).mappings().all()
        if not rows:
            raise RequestNotFoundError("Request not found.")
        events = [
            RequestEventOut(
                id=row["event_id"],
                kind=row["event_kind"],
                status=row["event_status"],
                customer_message=row["customer_message"],
                created_at=row["event_created_at"],
            )
            for row in rows
            if row["event_id"] is not None
        ]
        replies: list[PublicTicketReply] = []
        if kind == "ticket":
            replies = [
                PublicTicketReply.model_validate(message)
                for message in db.scalars(
                    select(TicketMessage)
                    .where(
                        TicketMessage.ticket_id == request_id,
                        TicketMessage.visibility == "public",
                    )
                    .order_by(TicketMessage.id.asc())
                )
            ]
        return RequestDetail(
            kind=kind,
            **{
                key: rows[0][key]
                for key in ("id", "order_id", "amount", "reason", "status", "created_at")
            },
            legacy_history=not any(event.kind == "created" for event in events),
            events=events,
            replies=replies,
        )
