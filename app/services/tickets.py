from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.db import session_scope
from app.models import (
    Customer,
    Identity,
    IdentityRole,
    Message,
    Order,
    Ticket,
    TicketMessage,
    TicketStatus,
    utc_now,
)
from app.schemas import (
    ConversationMessageOut,
    OrderOut,
    PublicTicketReply,
    Result,
    StaffTicketDetail,
    StaffTicketSummary,
    TicketMessageOut,
)
from app.services.notifications import emit_notification
from app.services.orders import OrderNotFoundError, _is_valid_id
from app.services.request_events import record_ticket_event


class TicketNotFoundError(LookupError):
    pass


def _clean_conversation_id(conversation_id: object) -> str | None:
    if not isinstance(conversation_id, str):
        return None
    cleaned = conversation_id.strip()
    if not cleaned or len(cleaned) > 64:
        return None
    return cleaned


def _owned_conversation(db: Session, customer_id: int, conversation_id: str | None) -> str | None:
    """Accept a conversation only after finding messages owned by this customer."""
    cleaned = _clean_conversation_id(conversation_id)
    if cleaned is None:
        return None
    owned = db.scalar(
        select(Message.id)
        .where(Message.conversation_id == cleaned, Message.customer_id == customer_id)
        .limit(1)
    )
    if owned is None:
        return None
    return cleaned


def _owned_origin_message(
    db: Session, customer_id: int, conversation_id: str | None, message_id: int | None
) -> int | None:
    if conversation_id is None or not _is_valid_id(message_id):
        return None
    return db.scalar(
        select(Message.id).where(
            Message.id == message_id,
            Message.customer_id == customer_id,
            Message.conversation_id == conversation_id,
        )
    )


def create_ticket(
    customer_id: int,
    summary: str,
    order_id: int | None = None,
    *,
    conversation_id: str | None = None,
    origin_message_id: int | None = None,
    session: Session | None = None,
) -> Ticket:
    """Create an open ticket; validate ownership if an order is supplied."""
    if not isinstance(summary, str) or not summary.strip():
        raise ValueError("Ticket summary must not be empty")
    if not _is_valid_id(customer_id):
        if order_id is not None:
            raise OrderNotFoundError("Order not found")
        raise ValueError("Invalid customer ID")
    if order_id is not None and not _is_valid_id(order_id):
        raise OrderNotFoundError("Order not found")

    with session_scope(session) as db:
        if order_id is not None:
            owned_order_id = db.scalar(
                select(Order.id).where(Order.id == order_id, Order.customer_id == customer_id)
            )
            if owned_order_id is None:
                raise OrderNotFoundError("Order not found")

        origin_conversation = _owned_conversation(db, customer_id, conversation_id)
        origin_message = _owned_origin_message(
            db, customer_id, origin_conversation, origin_message_id
        )
        ticket = Ticket(
            customer_id=customer_id,
            order_id=order_id,
            summary=summary.strip(),
            status=TicketStatus.OPEN,
            created_at=utc_now(),
            origin_conversation_id=origin_conversation,
            origin_message_id=origin_message,
        )
        db.add(ticket)
        db.flush()
        record_ticket_event(db, ticket, created=True)
        return ticket


def link_ticket_origin(
    ticket_id: int,
    customer_id: int,
    conversation_id: str | None,
    origin_message_id: int | None = None,
    *,
    session: Session | None = None,
) -> None:
    """Attach a server-verified conversation/message to a ticket without crossing customers."""
    if not _is_valid_id(ticket_id) or not _is_valid_id(customer_id):
        return
    with session_scope(session) as db:
        ticket = db.scalar(
            select(Ticket).where(Ticket.id == ticket_id, Ticket.customer_id == customer_id)
        )
        if ticket is None:
            return
        origin_conversation = _owned_conversation(db, customer_id, conversation_id)
        if origin_conversation is None:
            return
        old_origin = ticket.origin_conversation_id
        new_message = _owned_origin_message(db, customer_id, origin_conversation, origin_message_id)
        if origin_conversation != old_origin or ticket.origin_message_id != new_message:
            ticket.origin_conversation_id = origin_conversation
            ticket.origin_message_id = new_message
            db.flush()


def _lock_ticket_row(db: Session, ticket_id: int):
    stmt = select(
        Ticket.id,
        Ticket.customer_id,
        Ticket.status,
        Ticket.assigned_identity_id,
        Ticket.assigned_at,
    ).where(Ticket.id == ticket_id)
    if db.get_bind().dialect.name == "postgresql":
        stmt = stmt.with_for_update()
    return db.execute(stmt).one_or_none()


def close_ticket(ticket_id: int, *, session: Session | None = None) -> Result:
    """Internal staff operation; not exposed to customer APIs or model tools."""
    if not _is_valid_id(ticket_id):
        return Result(ok=False, message="Ticket not found.")
    with session_scope(session) as db:
        stmt = select(Ticket.id, Ticket.status).where(Ticket.id == ticket_id)
        if db.get_bind().dialect.name == "postgresql":
            stmt = stmt.with_for_update()
        current = db.execute(stmt).one_or_none()
        if current is None:
            return Result(ok=False, message="Ticket not found.")
        if current.status != TicketStatus.OPEN:
            return Result(
                ok=False, message="Ticket is already resolved.", data={"ticket_id": ticket_id}
            )
        ticket = db.get(Ticket, ticket_id)
        ticket.status = TicketStatus.CLOSED
        record_ticket_event(db, ticket)
        return Result(ok=True, message="Support request resolved.", data={"ticket_id": ticket.id})


def reopen_ticket(ticket_id: int, *, session: Session | None = None) -> Result:
    if not _is_valid_id(ticket_id):
        return Result(ok=False, message="Ticket not found.")
    with session_scope(session) as db:
        current = _lock_ticket_row(db, ticket_id)
        if current is None:
            return Result(ok=False, message="Ticket not found.")
        if current.status != TicketStatus.CLOSED:
            return Result(
                ok=False, message="Ticket is already open.", data={"ticket_id": ticket_id}
            )
        ticket = db.get(Ticket, ticket_id)
        ticket.status = TicketStatus.OPEN
        record_ticket_event(db, ticket, reopened=True)
        return Result(ok=True, message="Support request reopened.", data={"ticket_id": ticket.id})


def claim_ticket(
    ticket_id: int, *, staff_identity_id: int | None = None, session: Session | None = None
) -> Result:
    """Atomically claim an unassigned ticket; a second staff member gets a conflict."""
    if not _is_valid_id(ticket_id):
        return Result(ok=False, message="Ticket not found.")
    with session_scope(session) as db:
        now = utc_now()
        claimed = db.execute(
            update(Ticket)
            .where(Ticket.id == ticket_id, Ticket.assigned_at.is_(None))
            .values(assigned_identity_id=staff_identity_id, assigned_at=now)
            .returning(Ticket.id)
        ).scalar_one_or_none()
        if claimed is None:
            current = db.execute(
                select(Ticket.id, Ticket.assigned_identity_id).where(Ticket.id == ticket_id)
            ).one_or_none()
            if current is None:
                return Result(ok=False, message="Ticket not found.")
            return Result(
                ok=False,
                message="Ticket is already assigned to another staff member.",
                data={
                    "ticket_id": ticket_id,
                    "conflict": "already_assigned",
                    "assigned_identity_id": current.assigned_identity_id,
                },
            )
        ticket = db.get(Ticket, ticket_id)
        ticket.assigned_identity_id = staff_identity_id
        ticket.assigned_at = now
        db.flush()
        return Result(
            ok=True,
            message=f"Ticket #{ticket.id} assigned.",
            data={
                "ticket_id": ticket.id,
                "assigned_identity_id": ticket.assigned_identity_id,
                "assigned_at": ticket.assigned_at.isoformat(),
            },
        )


def assign_ticket(
    ticket_id: int, staff_identity_id: int, *, session: Session | None = None
) -> Result:
    if not _is_valid_id(ticket_id):
        return Result(ok=False, message="Ticket not found.")
    if not _is_valid_id(staff_identity_id):
        return Result(ok=False, message="Staff account not found.")
    with session_scope(session) as db:
        identity = db.get(Identity, staff_identity_id)
        if identity is None or identity.role != IdentityRole.STAFF:
            return Result(ok=False, message="Staff account not found.")
        current = _lock_ticket_row(db, ticket_id)
        if current is None:
            return Result(ok=False, message="Ticket not found.")
        ticket = db.get(Ticket, ticket_id)
        ticket.assigned_identity_id = staff_identity_id
        ticket.assigned_at = utc_now()
        db.flush()
        return Result(
            ok=True,
            message=f"Ticket #{ticket.id} assigned.",
            data={
                "ticket_id": ticket.id,
                "assigned_identity_id": ticket.assigned_identity_id,
                "assigned_at": ticket.assigned_at.isoformat(),
            },
        )


def _validate_body(body: object) -> str | None:
    if not isinstance(body, str):
        return None
    cleaned = body.strip()
    if not cleaned or len(cleaned) > 4000:
        return None
    return cleaned


def add_staff_reply(
    ticket_id: int,
    body: str,
    *,
    private: bool = False,
    staff_identity_id: int | None = None,
    session: Session | None = None,
) -> Result:
    """Persist a staff public reply or private note; never touches agent/refund state."""
    cleaned = _validate_body(body)
    if cleaned is None:
        return Result(ok=False, message="Message must be between 1 and 4000 characters.")
    if not _is_valid_id(ticket_id):
        return Result(ok=False, message="Ticket not found.")
    with session_scope(session) as db:
        current = _lock_ticket_row(db, ticket_id)
        if current is None:
            return Result(ok=False, message="Ticket not found.")
        message = TicketMessage(
            ticket_id=ticket_id,
            author_type="staff",
            author_staff_id=staff_identity_id,
            visibility="private" if private else "public",
            body=cleaned,
            created_at=utc_now(),
        )
        db.add(message)
        db.flush()
        if not private:
            emit_notification(
                db,
                customer_id=current.customer_id,
                event_key=f"ticket-message:{message.id}",
                kind="ticket_reply",
                request_kind="ticket",
                request_id=ticket_id,
                message="Support replied to your ticket.",
                created_at=message.created_at,
            )
        return Result(
            ok=True,
            message="Private note added." if private else "Public reply added.",
            data={
                "ticket_id": ticket_id,
                "message_id": message.id,
                "visibility": message.visibility,
                "body": message.body,
            },
        )


def add_customer_reply(
    customer_id: int,
    ticket_id: int,
    body: str,
    *,
    session: Session | None = None,
) -> PublicTicketReply:
    cleaned = _validate_body(body)
    if cleaned is None:
        raise ValueError("Message must be between 1 and 4000 characters.")
    if not _is_valid_id(customer_id) or not _is_valid_id(ticket_id):
        raise TicketNotFoundError("Request not found.")
    with session_scope(session) as db:
        owned = db.scalar(
            select(Ticket.id).where(Ticket.id == ticket_id, Ticket.customer_id == customer_id)
        )
        if owned is None:
            raise TicketNotFoundError("Request not found.")
        message = TicketMessage(
            ticket_id=ticket_id,
            author_type="customer",
            author_staff_id=None,
            visibility="public",
            body=cleaned,
            created_at=utc_now(),
        )
        db.add(message)
        db.flush()
        return PublicTicketReply.model_validate(message)


def _assigned_to_me(
    assigned_at, assigned_identity_id: int | None, viewer_identity_id: int | None
) -> bool:
    if assigned_at is None:
        return False
    if viewer_identity_id is None:
        # Explicit local demo staff has no identity row and is the only local staff user.
        return True
    return assigned_identity_id == viewer_identity_id


def _summary_from_row(row, viewer_identity_id: int | None) -> StaffTicketSummary:
    return StaffTicketSummary(
        id=row.id,
        customer_id=row.customer_id,
        customer_name=row.customer_name,
        order_id=row.order_id,
        summary=row.summary,
        status=row.status,
        created_at=row.created_at,
        origin_conversation_id=row.origin_conversation_id,
        legacy_context=row.origin_conversation_id is None,
        assigned_identity_id=row.assigned_identity_id,
        assigned_at=row.assigned_at,
        assigned_to_me=_assigned_to_me(
            row.assigned_at, row.assigned_identity_id, viewer_identity_id
        ),
    )


def list_staff_inbox(
    *,
    status: str = "open",
    assignment: str = "all",
    viewer_identity_id: int | None = None,
    order_id: int | None = None,
    customer_id: int | None = None,
    limit: int = 100,
    before_id: int | None = None,
    session: Session | None = None,
) -> list[StaffTicketSummary]:
    if status not in ("open", "closed", "all"):
        raise ValueError("Invalid ticket status filter.")
    if assignment not in ("all", "unassigned", "mine"):
        raise ValueError("Invalid ticket assignment filter.")
    if type(limit) is not int or not 1 <= limit <= 200:
        raise ValueError("Limit must be between 1 and 200.")
    with session_scope(session) as db:
        stmt = select(
            Ticket.id,
            Ticket.customer_id,
            Customer.name.label("customer_name"),
            Ticket.order_id,
            Ticket.summary,
            Ticket.status,
            Ticket.created_at,
            Ticket.origin_conversation_id,
            Ticket.assigned_identity_id,
            Ticket.assigned_at,
        ).join(Customer, Customer.id == Ticket.customer_id)
        if status != "all":
            stmt = stmt.where(Ticket.status == TicketStatus(status))
        if assignment == "unassigned":
            stmt = stmt.where(Ticket.assigned_at.is_(None))
        elif assignment == "mine":
            if viewer_identity_id is None:
                stmt = stmt.where(Ticket.assigned_at.is_not(None))
            else:
                stmt = stmt.where(
                    Ticket.assigned_at.is_not(None),
                    Ticket.assigned_identity_id == viewer_identity_id,
                )
        if order_id is not None:
            if not _is_valid_id(order_id):
                return []
            stmt = stmt.where(Ticket.order_id == order_id)
        if customer_id is not None:
            if not _is_valid_id(customer_id):
                return []
            stmt = stmt.where(Ticket.customer_id == customer_id)
        if before_id is not None:
            stmt = stmt.where(Ticket.id < before_id)
        stmt = stmt.order_by(Ticket.id.desc()).limit(limit)
        return [_summary_from_row(row, viewer_identity_id) for row in db.execute(stmt)]


def get_staff_ticket(
    ticket_id: int,
    *,
    viewer_identity_id: int | None = None,
    session: Session | None = None,
) -> StaffTicketDetail:
    if not _is_valid_id(ticket_id):
        raise TicketNotFoundError("Ticket not found.")
    with session_scope(session) as db:
        row = db.execute(
            select(
                Ticket.id,
                Ticket.customer_id,
                Customer.name.label("customer_name"),
                Ticket.order_id,
                Ticket.summary,
                Ticket.status,
                Ticket.created_at,
                Ticket.origin_conversation_id,
                Ticket.assigned_identity_id,
                Ticket.assigned_at,
            )
            .join(Customer, Customer.id == Ticket.customer_id)
            .where(Ticket.id == ticket_id)
        ).one_or_none()
        if row is None:
            raise TicketNotFoundError("Ticket not found.")

        order_out = None
        if row.order_id is not None:
            order = db.scalar(
                select(Order).where(Order.id == row.order_id, Order.customer_id == row.customer_id)
            )
            if order is not None:
                order_out = OrderOut.model_validate(order)

        conversation: list[ConversationMessageOut] = []
        if row.origin_conversation_id is not None:
            conversation = [
                ConversationMessageOut.model_validate(message)
                for message in db.scalars(
                    select(Message)
                    .where(
                        Message.customer_id == row.customer_id,
                        Message.conversation_id == row.origin_conversation_id,
                    )
                    .order_by(Message.id.asc())
                )
            ]

        thread = [
            TicketMessageOut.model_validate(message)
            for message in db.scalars(
                select(TicketMessage)
                .where(TicketMessage.ticket_id == row.id)
                .order_by(TicketMessage.id.asc())
            )
        ]
        base = _summary_from_row(row, viewer_identity_id)
        return StaffTicketDetail(
            **base.model_dump(),
            order=order_out,
            conversation_messages=conversation,
            thread=thread,
        )


def public_replies(ticket_id: int, *, session: Session | None = None) -> list[PublicTicketReply]:
    """Return only public replies; private notes are never selected."""
    with session_scope(session) as db:
        rows = db.scalars(
            select(TicketMessage)
            .where(
                TicketMessage.ticket_id == ticket_id,
                TicketMessage.visibility == "public",
            )
            .order_by(TicketMessage.id.asc())
        )
        return [PublicTicketReply.model_validate(row) for row in rows]
