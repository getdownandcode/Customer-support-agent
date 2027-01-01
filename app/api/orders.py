from fastapi import APIRouter, Depends, HTTPException, Response

from app.api.dependencies import (
    AuthDep,
    CustomerDep,
    SessionDep,
    require_csrf,
    require_tracking_session,
)
from app.config import get_settings
from app.schemas import OrderOut
from app.services.auth import NO_STORE_HEADERS
from app.services.orders import list_orders
from app.services.showcase import ShowcaseConflict, populate_account, showcase_eligible

router = APIRouter(prefix="/api/orders", tags=["orders"])


@router.get("", dependencies=[Depends(require_tracking_session)])
def orders(customer_id: CustomerDep, session: SessionDep) -> list[OrderOut]:
    return [OrderOut.model_validate(order) for order in list_orders(customer_id, session=session)]


@router.get("/showcase", dependencies=[Depends(require_tracking_session)])
def showcase_status(auth: AuthDep, session: SessionDep, response: Response) -> dict[str, bool]:
    response.headers.update(NO_STORE_HEADERS)
    return {
        "eligible": (
            get_settings().showcase_enabled
            and not auth.local_demo
            and auth.customer_id is not None
            and showcase_eligible(session, auth.customer_id)
        )
    }


@router.post("/showcase", dependencies=[Depends(require_csrf)])
def load_showcase(auth: AuthDep, session: SessionDep, response: Response) -> dict[str, bool]:
    if not get_settings().showcase_enabled:
        raise HTTPException(404, "Sample data is disabled.", headers=NO_STORE_HEADERS)
    if auth.local_demo or auth.customer_id is None:
        raise HTTPException(403, "Sign in to load sample data.", headers=NO_STORE_HEADERS)
    try:
        populate_account(session, auth.customer_id)
    except ShowcaseConflict as exc:
        raise HTTPException(409, str(exc), headers=NO_STORE_HEADERS) from None
    except ValueError:
        raise HTTPException(
            503, "Sample data is temporarily unavailable.", headers=NO_STORE_HEADERS
        ) from None
    response.headers.update(NO_STORE_HEADERS)
    return {"ok": True}
