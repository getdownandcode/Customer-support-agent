from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response

from app.api.dependencies import SessionDep, StaffDep, require_csrf, require_staff
from app.schemas import (
    AssignTicketRequest,
    Result,
    StaffMessageRequest,
    StaffTicketDetail,
    StaffTicketSummary,
    TicketSummaryOut,
)
from app.services.auth import NO_STORE_HEADERS
from app.services.support_summary import (
    SUMMARY_LABEL,
    SummaryUnavailableError,
    generate_ticket_summary,
)
from app.services.tickets import (
    TicketNotFoundError,
    add_staff_reply,
    assign_ticket,
    claim_ticket,
    close_ticket,
    get_staff_ticket,
    list_staff_inbox,
    reopen_ticket,
)


def no_store(response: Response):
    response.headers.update(NO_STORE_HEADERS)


router = APIRouter(
    prefix="/api/admin/support/tickets",
    tags=["support-inbox"],
    dependencies=[Depends(require_staff), Depends(no_store)],
)

TicketId = Annotated[int, Path(gt=0, le=2_147_483_647)]


def _result_response(result: Result) -> Result:
    if not result.ok:
        status = 404 if not result.data else 409
        raise HTTPException(status_code=status, detail=result.message, headers=NO_STORE_HEADERS)
    return result


@router.get("")
def inbox(
    auth: StaffDep,
    session: SessionDep,
    response: Response,
    status: Literal["open", "closed", "all"] = "open",
    assignment: Literal["all", "unassigned", "mine"] = "all",
    order_id: Annotated[int | None, Query(gt=0, le=2_147_483_647)] = None,
    customer_id: Annotated[int | None, Query(gt=0, le=2_147_483_647)] = None,
    before_id: Annotated[int | None, Query(gt=0, le=2_147_483_647)] = None,
) -> list[StaffTicketSummary]:
    response.headers.update(NO_STORE_HEADERS)
    return list_staff_inbox(
        status=status,
        assignment=assignment,
        viewer_identity_id=auth.identity_id,
        order_id=order_id,
        customer_id=customer_id,
        before_id=before_id,
        session=session,
    )


@router.get("/{ticket_id}")
def detail(
    ticket_id: TicketId,
    auth: StaffDep,
    session: SessionDep,
    response: Response,
) -> StaffTicketDetail:
    response.headers.update(NO_STORE_HEADERS)
    try:
        return get_staff_ticket(ticket_id, viewer_identity_id=auth.identity_id, session=session)
    except TicketNotFoundError:
        raise HTTPException(404, "Ticket not found.", headers=NO_STORE_HEADERS) from None


@router.post("/{ticket_id}/claim", dependencies=[Depends(require_csrf)])
def claim(ticket_id: TicketId, auth: StaffDep, session: SessionDep) -> Result:
    result = claim_ticket(ticket_id, staff_identity_id=auth.identity_id, session=session)
    return _result_response(result)


@router.post("/{ticket_id}/assign", dependencies=[Depends(require_csrf)])
def assign(ticket_id: TicketId, body: AssignTicketRequest, session: SessionDep) -> Result:
    result = assign_ticket(ticket_id, body.identity_id, session=session)
    return _result_response(result)


@router.post("/{ticket_id}/replies", dependencies=[Depends(require_csrf)])
def reply(
    ticket_id: TicketId, body: StaffMessageRequest, auth: StaffDep, session: SessionDep
) -> Result:
    return _result_response(
        add_staff_reply(
            ticket_id,
            body.body,
            private=False,
            staff_identity_id=auth.identity_id,
            session=session,
        )
    )


@router.post("/{ticket_id}/notes", dependencies=[Depends(require_csrf)])
def note(
    ticket_id: TicketId, body: StaffMessageRequest, auth: StaffDep, session: SessionDep
) -> Result:
    return _result_response(
        add_staff_reply(
            ticket_id,
            body.body,
            private=True,
            staff_identity_id=auth.identity_id,
            session=session,
        )
    )


@router.post("/{ticket_id}/resolve", dependencies=[Depends(require_csrf)])
def resolve(ticket_id: TicketId, session: SessionDep) -> Result:
    return _result_response(close_ticket(ticket_id, session=session))


@router.post("/{ticket_id}/reopen", dependencies=[Depends(require_csrf)])
def reopen(ticket_id: TicketId, session: SessionDep) -> Result:
    return _result_response(reopen_ticket(ticket_id, session=session))


@router.post("/{ticket_id}/summary", dependencies=[Depends(require_csrf)])
def summary(ticket_id: TicketId, session: SessionDep) -> TicketSummaryOut:
    try:
        generated = generate_ticket_summary(ticket_id, session=session, release_session=True)
    except TicketNotFoundError:
        raise HTTPException(404, "Ticket not found.", headers=NO_STORE_HEADERS) from None
    except SummaryUnavailableError:
        raise HTTPException(
            503,
            "Ticket summary is unavailable right now. The inbox is still usable.",
            headers=NO_STORE_HEADERS,
        ) from None
    return TicketSummaryOut(summary=generated, label=SUMMARY_LABEL)
