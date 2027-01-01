from typing import Annotated

from fastapi import Depends, HTTPException, Request, Response
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_session
from app.services.auth import (
    NO_STORE_HEADERS,
    AuthConfigurationError,
    AuthContext,
    resolve_request_auth,
    verify_csrf_token,
)

# Commit before sending the response, so a failed commit cannot look successful.
SessionDep = Annotated[Session, Depends(get_session, scope="function")]


def current_auth(request: Request, session: SessionDep) -> AuthContext:
    cached = getattr(request.state, "auth", None)
    if isinstance(cached, AuthContext):
        return cached
    settings = get_settings()
    if settings.local_demo_misconfigured:
        raise HTTPException(
            status_code=503,
            detail="Authentication is misconfigured for hosted mode.",
            headers=NO_STORE_HEADERS,
        )
    if not settings.local_demo_enabled and not settings.auth_configured():
        raise HTTPException(
            status_code=503,
            detail="Authentication is not configured.",
            headers=NO_STORE_HEADERS,
        )
    try:
        auth = resolve_request_auth(request.cookies, settings=settings, session=session)
    except AuthConfigurationError as error:
        raise HTTPException(status_code=503, detail=str(error), headers=NO_STORE_HEADERS) from None
    if not auth.authenticated:
        raise HTTPException(
            status_code=401,
            detail="Authentication required.",
            headers=NO_STORE_HEADERS,
        )
    return auth


def require_csrf(request: Request, auth: Annotated[AuthContext, Depends(current_auth)]) -> None:
    if not verify_csrf_token(auth, request.headers.get("x-csrf-token")):
        raise HTTPException(
            status_code=403,
            detail="Invalid or missing CSRF token.",
            headers=NO_STORE_HEADERS,
        )


def current_customer_id(auth: Annotated[AuthContext, Depends(current_auth)]) -> int:
    if auth.customer_id is None:
        raise HTTPException(
            status_code=401,
            detail="Authentication required.",
            headers=NO_STORE_HEADERS,
        )
    return auth.customer_id


def require_staff(auth: Annotated[AuthContext, Depends(current_auth)]) -> AuthContext:
    if not auth.is_staff:
        raise HTTPException(
            status_code=403,
            detail="Staff access required.",
            headers=NO_STORE_HEADERS,
        )
    return auth


AuthDep = Annotated[AuthContext, Depends(current_auth)]
CustomerDep = Annotated[int, Depends(current_customer_id)]
StaffDep = Annotated[AuthContext, Depends(require_staff)]


def require_tracking_session(request: Request, response: Response, auth: AuthDep) -> None:
    # Bind reads to the session bootstrapped by this tab, including after cookie changes elsewhere.
    if not verify_csrf_token(auth, request.headers.get("x-csrf-token")):
        raise HTTPException(401, "Session changed. Refresh your session.", headers=NO_STORE_HEADERS)
    response.headers.update(NO_STORE_HEADERS)
