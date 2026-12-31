from typing import Annotated

from fastapi import Depends
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_session


def current_customer_id() -> int:
    return get_settings().demo_customer_id


# Commit before sending the response, so a failed commit cannot look successful.
SessionDep = Annotated[Session, Depends(get_session, scope="function")]
CustomerDep = Annotated[int, Depends(current_customer_id)]
