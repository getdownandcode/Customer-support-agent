from fastapi import APIRouter

from app.api.dependencies import CustomerDep, SessionDep
from app.schemas import OrderOut
from app.services.orders import list_orders

router = APIRouter(prefix="/api/orders", tags=["orders"])


@router.get("")
def orders(customer_id: CustomerDep, session: SessionDep) -> list[OrderOut]:
    return [OrderOut.model_validate(order) for order in list_orders(customer_id, session=session)]
