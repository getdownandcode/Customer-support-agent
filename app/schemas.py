from datetime import datetime
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.models import OrderStatus, RefundStatus, TicketStatus


class RefundReason(StrEnum):
    MISSING = "missing"
    WRONG = "wrong"
    DAMAGED = "damaged"
    COLD = "cold"
    LATE = "late"
    NOT_ARRIVED = "not_arrived"


class Result(BaseModel):
    ok: bool
    message: str
    data: dict[str, Any] = Field(default_factory=dict)


class OrderItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    price: int = Field(ge=0)
    qty: int = Field(gt=0)


class OrderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    customer_id: int
    restaurant: str
    status: OrderStatus
    delivery_fee: int = Field(ge=0)
    total: int = Field(ge=0)
    placed_at: datetime
    eta: datetime
    delivered_at: datetime | None
    items: list[OrderItemOut]


class RefundOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    order_id: int
    amount: int = Field(ge=0)
    reason: str
    status: RefundStatus
    created_at: datetime


class TicketOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    customer_id: int
    order_id: int | None
    summary: str
    status: TicketStatus
    created_at: datetime


class PublicTicketReply(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    author_type: Literal["staff", "customer"]
    body: str
    created_at: datetime


class TicketMessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    ticket_id: int
    author_type: Literal["staff", "customer"]
    author_staff_id: int | None
    authored_by_me: bool = False
    visibility: Literal["public", "private"]
    body: str
    created_at: datetime


class StaffTicketSummary(BaseModel):
    id: int
    customer_id: int
    customer_name: str
    order_id: int | None
    summary: str
    status: TicketStatus
    created_at: datetime
    origin_conversation_id: str | None
    legacy_context: bool
    assigned_identity_id: int | None
    assigned_at: datetime | None
    assigned_to_me: bool


class ConversationMessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    role: str
    content: str
    created_at: datetime


class StaffTicketDetail(StaffTicketSummary):
    order: OrderOut | None
    conversation_messages: list[ConversationMessageOut]
    thread: list[TicketMessageOut]


class StaffMessageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    body: str = Field(min_length=1, max_length=4000, pattern=r"\S")


class AssignTicketRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    identity_id: int = Field(strict=True, ge=1, le=2_147_483_647)


class TicketSummaryOut(BaseModel):
    summary: str
    generated: Literal[True] = True
    label: str = "AI-generated summary"


class Source(BaseModel):
    source: str
    section: str
    content: str
    score: float


class Action(BaseModel):
    tool: str
    result: Result


class PendingAction(BaseModel):
    tool: Literal["cancel_order", "request_refund", "create_ticket"]
    arguments: dict[str, Any]
    proposed_at_message_id: int
    preflight_signature: dict[str, Any] | None = None


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    conversation_id: str = Field(min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")
    message: str = Field(min_length=1, max_length=4000, pattern=r"\S")
    pending_action_id: int | None = Field(default=None, strict=True, ge=1)


class ChatResponse(BaseModel):
    reply: str
    pending_action_id: int | None = None
    sources: list[Source] = Field(default_factory=list)
    actions: list[Action] = Field(default_factory=list)


class MessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    conversation_id: str
    role: str
    content: str
    meta_json: dict[str, Any]
    created_at: datetime


class RefundDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["approved", "rejected"]


class RefundPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_id: int = Field(strict=True, ge=1, le=2_147_483_647)
    reason: RefundReason
    item_ids: list[Annotated[int, Field(strict=True, ge=1, le=2_147_483_647)]] = Field(
        default_factory=list,
        max_length=100,
    )


class RefundConfirmRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    proposal_token: str = Field(min_length=1, max_length=128)


RequestKind = Literal["refund", "ticket"]
RequestStatus = Literal["pending", "approved", "rejected", "open", "closed"]


class RequestSummary(BaseModel):
    kind: RequestKind
    id: int
    order_id: int | None
    amount: int | None
    reason: str
    status: RequestStatus
    created_at: datetime


class RequestEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    kind: Literal["created", "reviewed", "closed", "reopened"]
    status: RequestStatus
    customer_message: str
    created_at: datetime


class RequestDetail(RequestSummary):
    legacy_history: bool
    events: list[RequestEventOut]
    replies: list[PublicTicketReply] = Field(default_factory=list)


class CustomerReplyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    body: str = Field(min_length=1, max_length=4000, pattern=r"\S")


class RequestPage(BaseModel):
    items: list[RequestSummary]
    next_cursor: str | None


NotificationKind = Literal["refund_reviewed", "ticket_reply", "ticket_resolved"]


class NotificationItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    kind: NotificationKind
    request_kind: RequestKind
    request_id: int
    message: str
    created_at: datetime
    read_at: datetime | None


class NotificationPage(BaseModel):
    items: list[NotificationItem]
    next_cursor: str | None
    unread_count: int


class NotificationRead(BaseModel):
    id: int
    read_at: datetime
    unread_count: int
