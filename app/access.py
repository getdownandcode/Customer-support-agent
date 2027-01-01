"""Server-side authorization and CSRF guard for API routes and admin static aliases."""

from __future__ import annotations

import html
import posixpath
from collections.abc import Iterator
from contextlib import contextmanager
from urllib.parse import unquote

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

from app.config import get_settings
from app.db import get_session, session_scope
from app.services.auth import (
    NO_STORE_HEADERS,
    AuthConfigurationError,
    resolve_request_auth,
    verify_csrf_token,
)

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_MAX_UNQUOTE_PASSES = 6


def normalize_request_path(path: str) -> tuple[str, bool]:
    """Normalize a URL path defensively, flagging null bytes or excessive re-encoding."""
    current = path
    for _ in range(_MAX_UNQUOTE_PASSES):
        if "\x00" in current:
            return "", True
        decoded = unquote(current)
        if decoded == current:
            break
        current = decoded
    else:
        if unquote(current) != current:
            return "", True
    if "\x00" in current:
        return "", True
    normalized = posixpath.normpath("/" + current.replace("\\", "/")).strip("/").lower()
    return normalized, False


def _route_policy(scope: Scope) -> tuple[str | None, bool]:
    """Return ('customer' | 'staff' | 'authenticated' | None, suspicious)."""
    path = scope.get("path", "")
    raw_path = scope.get("raw_path", b"")
    candidates = [path]
    if isinstance(raw_path, bytes) and raw_path:
        candidates.append(raw_path.decode("latin-1"))
    normalized_paths: list[str] = []
    for candidate in candidates:
        normalized, suspicious = normalize_request_path(candidate)
        if suspicious:
            return None, True
        normalized_paths.append(normalized)

    for normalized in normalized_paths:
        if normalized == "api/admin" or normalized.startswith("api/admin/"):
            return "staff", False
        if normalized in {"admin", "admin.html", "admin.js"} or normalized.startswith(
            ("admin/", "admin.")
        ):
            return "staff", False
    for normalized in normalized_paths:
        if normalized == "api/auth/logout":
            return "authenticated", False
        if (
            normalized == "api/refunds"
            or normalized.startswith("api/refunds/")
            or normalized == "api/orders"
            or normalized.startswith("api/orders/")
            or normalized == "api/chat"
            or normalized.startswith("api/chat/")
        ):
            return "customer", False
    return None, False


def is_admin_path(path: str, raw_path: bytes = b"") -> bool:
    """True when either decoded or raw path targets an admin page, asset, or API."""
    policy, suspicious = _route_policy({"path": path, "raw_path": raw_path})
    return suspicious or policy == "staff"


def _error_response(scope: Scope, status: int, detail: str) -> Response:
    headers = Headers(scope=scope)
    normalized, _ = normalize_request_path(scope.get("path", ""))
    is_api = normalized.startswith("api/") or normalized == "api"
    accept = headers.get("accept", "").lower()
    if not is_api and "text/html" in accept and normalized != "admin.js":
        safe_detail = html.escape(detail)
        action = (
            '<p><a href="/auth/login">Sign in</a> · <a href="/">Back to QuickBite</a></p>'
            if status == 401
            else '<p><a href="/">Back to QuickBite</a></p>'
        )
        body = (
            "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
            "<title>QuickBite Support</title></head>"
            f"<body><main><h1>Access restricted</h1><p>{safe_detail}</p>{action}</main></body>"
            "</html>"
        )
        return HTMLResponse(body, status_code=status, headers=NO_STORE_HEADERS)
    return JSONResponse({"detail": detail}, status_code=status, headers=NO_STORE_HEADERS)


def open_request_session(scope: Scope) -> Iterator[Session]:
    """Use FastAPI's get_session override when present (tests), else a fresh session_scope."""
    app = scope.get("app")
    overrides = getattr(app, "dependency_overrides", None)
    override = overrides.get(get_session) if isinstance(overrides, dict) else None
    if override is not None:
        generator = override()
        session = next(generator)
        try:
            yield session
        except Exception:
            try:
                generator.throw(RuntimeError("guard aborted"))
            except Exception:
                pass
            raise
        else:
            try:
                next(generator)
            except StopIteration:
                pass
        return
    with session_scope() as session:
        yield session


_short_lived_session = contextmanager(open_request_session)


def _resolve_guard_auth(scope, cookies, settings):
    # Create, use and close the synchronous Session inside one worker thread.
    with _short_lived_session(scope) as session:
        return resolve_request_auth(cookies, settings=settings, session=session)


class AuthGuard:
    """Enforce session authentication, staff roles and CSRF before routes or static files."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        settings = get_settings()
        normalized_path, suspicious = normalize_request_path(scope.get("path", ""))
        if suspicious:
            await _error_response(scope, 400, "Invalid request path.")(scope, receive, send)
            return

        if normalized_path == "health":
            await self.app(scope, receive, send)
            return

        # Never permit LOCAL_DEMO_MODE on Vercel, even on public bootstrap/assets.
        if settings.local_demo_misconfigured:
            await _error_response(scope, 503, "Authentication is misconfigured for hosted mode.")(
                scope, receive, send
            )
            return

        policy, suspicious_raw = _route_policy(scope)
        if suspicious_raw:
            await _error_response(scope, 400, "Invalid request path.")(scope, receive, send)
            return
        if policy is None:
            await self.app(scope, receive, send)
            return

        if not settings.local_demo_enabled and not settings.auth_configured():
            await _error_response(scope, 503, "Authentication is not configured.")(
                scope, receive, send
            )
            return

        request = Request(scope)
        # Fast-path anonymous requests without touching the database.
        if (
            not settings.local_demo_enabled
            and settings.session_cookie_name() not in request.cookies
        ):
            await _error_response(scope, 401, "Authentication required.")(scope, receive, send)
            return
        try:
            auth = await run_in_threadpool(_resolve_guard_auth, scope, request.cookies, settings)
        except AuthConfigurationError as error:
            await _error_response(scope, 503, str(error))(scope, receive, send)
            return
        except SQLAlchemyError:
            await _error_response(scope, 503, "Support is temporarily unavailable. Please retry.")(
                scope, receive, send
            )
            return

        if not auth.authenticated:
            await _error_response(scope, 401, "Authentication required.")(scope, receive, send)
            return
        if policy == "staff" and not auth.is_staff:
            await _error_response(scope, 403, "Staff access required.")(scope, receive, send)
            return

        method = scope.get("method", "GET").upper()
        if method not in SAFE_METHODS:
            supplied_csrf = request.headers.get("x-csrf-token")
            if not verify_csrf_token(auth, supplied_csrf):
                await _error_response(scope, 403, "Invalid or missing CSRF token.")(
                    scope, receive, send
                )
                return

        scope.setdefault("state", {})["auth"] = auth
        await self.app(scope, receive, send)


# Backwards-compatible symbol alias for any caller importing DemoAccess.
DemoAccess = AuthGuard
