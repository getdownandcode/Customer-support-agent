from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response

from app.api.dependencies import AuthDep, CustomerDep, SessionDep, require_csrf
from app.schemas import (
    CustomerReplyRequest,
    PublicTicketReply,
    RequestDetail,
    RequestKind,
    RequestPage,
    RequestStatus,
)
from app.services.auth import NO_STORE_HEADERS, verify_csrf_token
from app.services.requests import (
    InvalidCursorError,
    RequestNotFoundError,
    get_request,
    list_requests,
)
from app.services.tickets import TicketNotFoundError, add_customer_reply


def require_tracking_session(request: Request, auth: AuthDep) -> None:
    # Bind reads to the session bootstrapped by this tab, including after cookie changes elsewhere.
    if not verify_csrf_token(auth, request.headers.get("x-csrf-token")):
        raise HTTPException(401, "Session changed. Refresh your session.", headers=NO_STORE_HEADERS)


router = APIRouter(
    prefix="/api/requests", tags=["requests"], dependencies=[Depends(require_tracking_session)]
)


@router.get("")
def requests(
    customer_id: CustomerDep,
    session: SessionDep,
    response: Response,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
    cursor: Annotated[str | None, Query(min_length=1, max_length=512)] = None,
    kind: RequestKind | None = None,
    status: RequestStatus | None = None,
) -> RequestPage:
    response.headers.update(NO_STORE_HEADERS)
    try:
        return list_requests(
            customer_id, limit=limit, cursor=cursor, kind=kind, status=status, session=session
        )
    except InvalidCursorError as error:
        raise HTTPException(422, str(error), headers=NO_STORE_HEADERS) from None


@router.get("/{kind}/{request_id}")
def request_detail(
    kind: RequestKind,
    request_id: Annotated[int, Path(gt=0, le=2_147_483_647)],
    customer_id: CustomerDep,
    session: SessionDep,
    response: Response,
) -> RequestDetail:
    response.headers.update(NO_STORE_HEADERS)
    try:
        return get_request(customer_id, kind, request_id, session=session)
    except RequestNotFoundError:
        raise HTTPException(404, "Request not found.", headers=NO_STORE_HEADERS) from None


@router.post("/ticket/{ticket_id}/replies", dependencies=[Depends(require_csrf)])
def reply_to_ticket(
    ticket_id: Annotated[int, Path(gt=0, le=2_147_483_647)],
    body: CustomerReplyRequest,
    customer_id: CustomerDep,
    session: SessionDep,
    response: Response,
) -> PublicTicketReply:
    response.headers.update(NO_STORE_HEADERS)
    try:
        return add_customer_reply(customer_id, ticket_id, body.body, session=session)
    except (TicketNotFoundError, ValueError):
        raise HTTPException(404, "Request not found.", headers=NO_STORE_HEADERS) from None
