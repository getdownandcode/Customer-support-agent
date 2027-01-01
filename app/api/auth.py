"""OIDC login/callback, session bootstrap (/api/auth/me), and logout routes."""

from __future__ import annotations

import logging
from contextlib import contextmanager
from typing import Any

import httpx2
from authlib.integrations.base_client.errors import OAuthError
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from joserfc.errors import JoseError
from starlette.concurrency import run_in_threadpool

from app.access import open_request_session
from app.api.dependencies import AuthDep, SessionDep, require_csrf
from app.config import Settings, get_settings
from app.services.auth import (
    LOGIN_COOKIE_PATH,
    NO_STORE_HEADERS,
    SESSION_COOKIE_PATH,
    AuthConfigurationError,
    OIDCProviderError,
    build_oidc_client,
    consume_login_state,
    create_auth_session,
    exchange_and_verify_oidc_code,
    resolve_request_auth,
    revoke_session,
    revoke_session_by_token,
    store_login_state,
)
from app.services.identity import IdentityError, resolve_identity

logger = logging.getLogger(__name__)
router = APIRouter(tags=["auth"])
_session_ctx = contextmanager(open_request_session)


def get_oidc_client(settings: Settings) -> Any:
    """Indirection point for offline tests using httpx2.MockTransport."""
    return build_oidc_client(settings)


def _clear_binding_cookie(response: Response, settings: Settings) -> None:
    response.delete_cookie(
        key=settings.login_binding_cookie_name(),
        path=LOGIN_COOKIE_PATH,
        secure=settings.cookie_secure(),
        httponly=True,
        samesite="lax",
    )


def _clear_session_cookie(response: Response, settings: Settings) -> None:
    response.delete_cookie(
        key=settings.session_cookie_name(),
        path=SESSION_COOKIE_PATH,
        secure=settings.cookie_secure(),
        httponly=True,
        samesite="lax",
    )


def _auth_error(status: int, detail: str, *, clear_binding: Settings | None = None) -> JSONResponse:
    response = JSONResponse({"detail": detail}, status_code=status, headers=NO_STORE_HEADERS)
    if clear_binding is not None:
        _clear_binding_cookie(response, clear_binding)
    return response


@router.get("/api/auth/me")
def auth_me(request: Request) -> JSONResponse:
    settings = get_settings()
    if settings.local_demo_misconfigured:
        return _auth_error(503, "Authentication is misconfigured for hosted mode.")
    configured = settings.auth_configured()
    # Fast-path anonymous bootstrap requests with zero database connections.
    if not settings.local_demo_enabled and (
        not configured or settings.session_cookie_name() not in request.cookies
    ):
        return JSONResponse(
            {
                "authenticated": False,
                "local_demo": False,
                "role": None,
                "customer": None,
                "csrf_token": None,
                "login_url": "/auth/login",
                "auth_configured": configured,
            },
            headers=NO_STORE_HEADERS,
        )
    try:
        with _session_ctx(request.scope) as session:
            auth = resolve_request_auth(request.cookies, settings=settings, session=session)
    except AuthConfigurationError as error:
        return _auth_error(503, str(error))
    return JSONResponse(auth.to_me_payload(auth_configured=configured), headers=NO_STORE_HEADERS)


def _store_state(scope, settings, state, nonce, code_verifier):
    with _session_ctx(scope) as db:
        return store_login_state(
            state,
            nonce,
            code_verifier,
            session=db,
            ttl_seconds=settings.auth_login_state_ttl_seconds,
        )


def _consume_state(scope, state, binding_token):
    with _session_ctx(scope) as db:
        return consume_login_state(state, binding_token, session=db)


def _finish_login(scope, settings, issuer, subject, display_name, old_cookie):
    with _session_ctx(scope) as db:
        identity = resolve_identity(issuer, subject, display_name=display_name, session=db)
        if old_cookie:
            revoke_session_by_token(old_cookie, session=db)
        raw_token, _ = create_auth_session(
            identity.id,
            session=db,
            ttl_seconds=settings.auth_session_ttl_seconds,
        )
        return raw_token


@router.get("/auth/login", include_in_schema=False)
async def auth_login(request: Request) -> Response:
    settings = get_settings()
    config_error = settings.oidc_config_error()
    if config_error is not None:
        return _auth_error(503, "Sign-in is not configured.")
    try:
        client = get_oidc_client(settings)
        rv = await client.create_authorization_url(settings.oidc_redirect_uri())
    except AuthConfigurationError:
        return _auth_error(503, "Sign-in is not configured.")
    except (OAuthError, JoseError, httpx2.HTTPError, RuntimeError, ValueError) as error:
        logger.warning("OIDC login initialization failed (%s).", type(error).__name__)
        return _auth_error(502, "Identity provider is temporarily unavailable.")

    state = rv.get("state")
    nonce = rv.get("nonce")
    code_verifier = rv.get("code_verifier")
    auth_url = rv.get("url")
    if not all(isinstance(v, str) and v for v in (state, nonce, code_verifier, auth_url)):
        return _auth_error(502, "Identity provider returned an invalid authorization setup.")

    binding_token = await run_in_threadpool(
        _store_state,
        request.scope,
        settings,
        state,
        nonce,
        code_verifier,
    )

    response = RedirectResponse(auth_url, status_code=302, headers=NO_STORE_HEADERS)
    response.set_cookie(
        key=settings.login_binding_cookie_name(),
        value=binding_token,
        max_age=settings.auth_login_state_ttl_seconds,
        path=LOGIN_COOKIE_PATH,
        secure=settings.cookie_secure(),
        httponly=True,
        samesite="lax",
    )
    return response


@router.get("/auth/callback", include_in_schema=False)
async def auth_callback(request: Request) -> Response:
    settings = get_settings()
    if settings.oidc_config_error() is not None:
        return _auth_error(503, "Sign-in is not configured.", clear_binding=settings)

    if request.query_params.get("error"):
        return _auth_error(400, "Sign-in was cancelled or denied.", clear_binding=settings)

    code = request.query_params.get("code")
    state = request.query_params.get("state")
    binding_token = request.cookies.get(settings.login_binding_cookie_name())
    if not code or not state or not binding_token:
        return _auth_error(
            400,
            "Sign-in session is invalid or expired. Please try again.",
            clear_binding=settings,
        )

    # Consume state atomically and release the DB connection before outbound HTTP calls.
    consumed = await run_in_threadpool(_consume_state, request.scope, state, binding_token)
    if consumed is None:
        return _auth_error(
            400,
            "Sign-in session is invalid or expired. Please try again.",
            clear_binding=settings,
        )
    nonce, code_verifier = consumed

    try:
        client = get_oidc_client(settings)
        issuer, subject, display_name = await exchange_and_verify_oidc_code(
            client,
            expected_issuer=settings.normalized_oidc_issuer(),
            expected_client_id=settings.oidc_client_id.strip(),
            redirect_uri=settings.oidc_redirect_uri(),
            code=code,
            nonce=nonce,
            code_verifier=code_verifier,
        )
    except AuthConfigurationError:
        return _auth_error(503, "Sign-in is not configured.", clear_binding=settings)
    except OIDCProviderError:
        return _auth_error(
            401,
            "Could not verify sign-in with the identity provider.",
            clear_binding=settings,
        )

    try:
        raw_session_token = await run_in_threadpool(
            _finish_login,
            request.scope,
            settings,
            issuer,
            subject,
            display_name,
            request.cookies.get(settings.session_cookie_name()),
        )
    except IdentityError:
        return _auth_error(
            400,
            "Identity provider returned invalid identity claims.",
            clear_binding=settings,
        )

    response = RedirectResponse("/", status_code=303, headers=NO_STORE_HEADERS)
    _clear_binding_cookie(response, settings)
    response.set_cookie(
        key=settings.session_cookie_name(),
        value=raw_session_token,
        max_age=settings.auth_session_ttl_seconds,
        path=SESSION_COOKIE_PATH,
        secure=settings.cookie_secure(),
        httponly=True,
        samesite="lax",
    )
    return response


@router.post("/api/auth/logout", dependencies=[Depends(require_csrf)])
def auth_logout(auth: AuthDep, session: SessionDep) -> JSONResponse:
    settings = get_settings()
    if auth.session_id is not None:
        revoke_session(auth.session_id, session=session)
    response = JSONResponse({"ok": True}, headers=NO_STORE_HEADERS)
    _clear_session_cookie(response, settings)
    return response
