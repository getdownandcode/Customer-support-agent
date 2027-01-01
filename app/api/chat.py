from typing import Annotated

from fastapi import APIRouter, Depends, Path
from sqlalchemy import select

from app.agent.loop import run_agent
from app.api.dependencies import CustomerDep, SessionDep, require_csrf, require_tracking_session
from app.api.stream import chat_stream
from app.models import Message
from app.schemas import ChatRequest, ChatResponse, MessageOut

router = APIRouter(prefix="/api/chat", tags=["chat"])
ConversationId = Annotated[str, Path(min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")]


@router.post("", dependencies=[Depends(require_csrf)])
def chat(body: ChatRequest, customer_id: CustomerDep, session: SessionDep) -> ChatResponse:
    return run_agent(
        customer_id,
        body.conversation_id,
        body.message,
        session=session,
        pending_action_id=body.pending_action_id,
    )


@router.post("/stream", dependencies=[Depends(require_csrf)])
def stream(body: ChatRequest, customer_id: CustomerDep):
    return chat_stream(body, customer_id)


@router.get("/{conversation_id}", dependencies=[Depends(require_tracking_session)])
def history(
    conversation_id: ConversationId, customer_id: CustomerDep, session: SessionDep
) -> list[MessageOut]:
    messages = session.scalars(
        select(Message)
        .where(Message.customer_id == customer_id, Message.conversation_id == conversation_id)
        .order_by(Message.id)
    )
    return [MessageOut.model_validate(message) for message in messages]
