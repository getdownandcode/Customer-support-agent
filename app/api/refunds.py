from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse

from app.api.dependencies import CustomerDep, SessionDep, require_csrf
from app.schemas import RefundConfirmRequest, RefundPreviewRequest
from app.services.auth import NO_STORE_HEADERS
from app.services.orders import OrderNotFoundError
from app.services.refund_proposals import confirm_refund_proposal, create_refund_preview

router = APIRouter(prefix="/api/refunds", tags=["refunds"], dependencies=[Depends(require_csrf)])


@router.post("/preview")
def preview(body: RefundPreviewRequest, customer_id: CustomerDep, session: SessionDep):
    try:
        result = create_refund_preview(customer_id, **body.model_dump(), session=session)
    except OrderNotFoundError:
        raise HTTPException(404, "Order not found.", headers=NO_STORE_HEADERS) from None
    return JSONResponse(result, headers=NO_STORE_HEADERS)


@router.post("/confirm")
def confirm(body: RefundConfirmRequest, customer_id: CustomerDep, session: SessionDep):
    status, result = confirm_refund_proposal(customer_id, body.proposal_token, session=session)
    # Return rather than raise so stale/expired transitions commit before the response.
    return JSONResponse(result, status_code=status, headers=NO_STORE_HEADERS)
