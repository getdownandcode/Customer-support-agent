"""Recipient-scoped in-app notifications; no polling worker or external delivery."""

import base64
import struct
from datetime import datetime

from sqlalchemy import func, select, true, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.models import Notification, utc_now
from app.schemas import (
    NotificationItem,
    NotificationKind,
    NotificationPage,
    NotificationRead,
    RequestKind,
)


class InvalidNotificationCursor(ValueError):
    pass


class NotificationNotFound(LookupError):
    pass


def emit_notification(
    session: Session,
    *,
    customer_id: int,
    event_key: str,
    kind: NotificationKind,
    request_kind: RequestKind,
    request_id: int,
    message: str,
    created_at: datetime,
) -> None:
    """Use the source transaction; duplicate delivery must not reset read state."""
    insert = sqlite_insert if session.get_bind().dialect.name == "sqlite" else pg_insert
    statement = insert(Notification).values(
        customer_id=customer_id,
        event_key=event_key,
        kind=kind,
        request_kind=request_kind,
        request_id=request_id,
        message=message,
        created_at=created_at,
    )
    session.execute(statement.on_conflict_do_nothing(index_elements=["customer_id", "event_key"]))


def _cursor_id(cursor: str, customer_id: int) -> int:
    try:
        version, owner, before = struct.unpack(
            ">Bii", base64.b64decode(cursor, altchars=b"-_", validate=True)
        )
        if version != 1 or owner != customer_id or before < 1:
            raise ValueError
    except (ValueError, struct.error):
        raise InvalidNotificationCursor("Invalid notification cursor. Refresh the list.") from None
    return before


def _unread_count_query(customer_id: int):
    return (
        select(func.count().label("unread_count"))
        .select_from(Notification)
        .where(Notification.customer_id == customer_id, Notification.read_at.is_(None))
    )


def list_notifications(
    customer_id: int, *, session: Session, limit: int = 20, cursor: str | None = None
) -> NotificationPage:
    if type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError("Page size must be between 1 and 50.")
    page_query = select(
        Notification.id,
        Notification.kind,
        Notification.request_kind,
        Notification.request_id,
        Notification.message,
        Notification.created_at,
        Notification.read_at,
    ).where(Notification.customer_id == customer_id)
    if cursor is not None:
        page_query = page_query.where(Notification.id < _cursor_id(cursor, customer_id))
    page = page_query.order_by(Notification.id.desc()).limit(limit + 1).subquery()
    count = _unread_count_query(customer_id).subquery()
    # Use one snapshot for the page and count. The aggregate returns a row even on empty pages.
    stmt = (
        select(page, count.c.unread_count)
        .select_from(count)
        .outerjoin(page, true())
        .order_by(page.c.id.desc())
    )
    results = session.execute(stmt).mappings().all()
    rows = [row for row in results if row["id"] is not None]
    next_cursor = None
    if len(rows) > limit:
        data = struct.pack(">Bii", 1, customer_id, rows[limit - 1]["id"])
        next_cursor = base64.urlsafe_b64encode(data).decode("ascii")
    return NotificationPage(
        items=[NotificationItem.model_validate(row) for row in rows[:limit]],
        next_cursor=next_cursor,
        unread_count=results[0]["unread_count"],
    )


def mark_notification_read(
    customer_id: int, notification_id: int, *, session: Session
) -> NotificationRead:
    owned = (Notification.id == notification_id, Notification.customer_id == customer_id)
    session.execute(
        update(Notification).where(*owned, Notification.read_at.is_(None)).values(read_at=utc_now())
    )
    read_at = session.scalar(select(Notification.read_at).where(*owned))
    if read_at is None:
        raise NotificationNotFound
    unread_count = session.execute(_unread_count_query(customer_id)).scalar_one()
    return NotificationRead(id=notification_id, read_at=read_at, unread_count=unread_count)
