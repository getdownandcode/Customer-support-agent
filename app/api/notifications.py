from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response

from app.api.dependencies import CustomerDep, SessionDep, require_csrf
from app.api.requests import require_tracking_session
from app.schemas import NotificationPage, NotificationRead
from app.services.auth import NO_STORE_HEADERS
from app.services.notifications import (
    InvalidNotificationCursor,
    NotificationNotFound,
    list_notifications,
    mark_notification_read,
)

router = APIRouter(prefix="/api/notifications", tags=["notifications"])


@router.get("", dependencies=[Depends(require_tracking_session)])
def notifications(
    customer_id: CustomerDep,
    session: SessionDep,
    response: Response,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
    cursor: Annotated[str | None, Query(min_length=1, max_length=512)] = None,
) -> NotificationPage:
    response.headers.update(NO_STORE_HEADERS)
    try:
        return list_notifications(customer_id, session=session, limit=limit, cursor=cursor)
    except InvalidNotificationCursor as error:
        raise HTTPException(422, str(error), headers=NO_STORE_HEADERS) from None


@router.post("/{notification_id}/read", dependencies=[Depends(require_csrf)])
def mark_read(
    notification_id: Annotated[int, Path(gt=0, le=2_147_483_647)],
    customer_id: CustomerDep,
    session: SessionDep,
    response: Response,
) -> NotificationRead:
    response.headers.update(NO_STORE_HEADERS)
    try:
        return mark_notification_read(customer_id, notification_id, session=session)
    except NotificationNotFound:
        raise HTTPException(404, "Notification not found.", headers=NO_STORE_HEADERS) from None
