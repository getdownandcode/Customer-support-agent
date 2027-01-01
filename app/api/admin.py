from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path
from sqlalchemy import select

from app.api.dependencies import SessionDep, require_csrf, require_staff
from app.models import Refund, RefundStatus, Ticket, TicketStatus
from app.schemas import RefundDecision, RefundOut, Result, TicketOut
from app.services.refunds import review_refund

router = APIRouter(prefix="/api/admin", tags=["admin"], dependencies=[Depends(require_staff)])


@router.get("/refunds")
def pending_refunds(session: SessionDep) -> list[RefundOut]:
    rows = session.scalars(
        select(Refund).where(Refund.status == RefundStatus.PENDING).order_by(Refund.id)
    )
    return [RefundOut.model_validate(refund) for refund in rows]


@router.post("/refunds/{refund_id}", dependencies=[Depends(require_csrf)])
def decide_refund(
    refund_id: Annotated[int, Path(gt=0, le=2_147_483_647)],
    body: RefundDecision,
    session: SessionDep,
) -> Result:
    result = review_refund(refund_id, body.decision, session=session)
    if not result.ok:
        raise HTTPException(status_code=409 if result.data else 404, detail=result.message)
    return result


@router.get("/tickets")
def open_tickets(session: SessionDep) -> list[TicketOut]:
    rows = session.scalars(
        select(Ticket).where(Ticket.status == TicketStatus.OPEN).order_by(Ticket.id)
    )
    return [TicketOut.model_validate(ticket) for ticket in rows]
