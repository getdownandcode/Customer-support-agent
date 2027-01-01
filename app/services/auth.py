"""DB-backed sessions, CSRF verification, and Authlib 1.10 OIDC client helpers."""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, TypeGuard

import httpx2
from authlib.integrations.base_client.errors import OAuthError
from authlib.integrations.starlette_client import OAuth
from authlib.oidc.discovery import get_well_known_url
from joserfc.errors import JoseError
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import AuthLoginState, AuthSession, Customer, Identity, IdentityRole, utc_now

logger = logging.getLogger(__name__)

NO_STORE_HEADERS = {"Cache-Control": "no-store"}
LOGIN_COOKIE_PATH = "/auth"
SESSION_COOKIE_PATH = "/"
_MAX_TOKEN_LENGTH = 512
_OIDC_CLIENT_NAME = "oidc"


class AuthError(RuntimeError):
    """Base error for authentication and OIDC failures."""


class AuthConfigurationError(AuthError):
    """Required authentication configuration is missing or invalid."""


class AuthenticationError(AuthError):
    """Request lacks a valid authenticated session."""


class AuthorizationError(AuthError):
    """Authenticated user lacks permission or failed CSRF verification."""


class OIDCFlowError(AuthError):
    """OIDC callback state/binding/parameters were invalid or cancelled."""


class OIDCProviderError(AuthError):
    """OIDC discovery, token exchange, or ID token verification failed."""


@dataclass(frozen=True)
class AuthContext:
    authenticated: bool
    local_demo: bool
    role: IdentityRole | None
    customer_id: int | None
    customer_name: str | None
    csrf_token: str | None
    session_id: int | None = None
    identity_id: int | None = None

    @property
    def is_staff(self) -> bool:
        return self.authenticated and self.role == IdentityRole.STAFF

    def to_me_payload(self, *, auth_configured: bool) -> dict[str, Any]:
        customer = (
            {"id": self.customer_id, "name": self.customer_name}
            if self.authenticated and self.customer_id is not None
            else None
        )
        return {
            "authenticated": self.authenticated,
            "local_demo": self.local_demo,
            "role": self.role.value if self.authenticated and self.role is not None else None,
            "customer": customer,
            "csrf_token": self.csrf_token if self.authenticated else None,
            "login_url": "/auth/login",
            "auth_configured": auth_configured,
        }


def hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def anonymous_context() -> AuthContext:
    return AuthContext(
        authenticated=False,
        local_demo=False,
        role=None,
        customer_id=None,
        customer_name=None,
        csrf_token=None,
    )


def local_demo_context(*, session: Session, customer_id: int) -> AuthContext:
    customer = session.get(Customer, customer_id)
    if customer is None:
        raise AuthConfigurationError("Local demo customer is missing. Run seed first.")
    return AuthContext(
        authenticated=True,
        local_demo=True,
        role=IdentityRole.STAFF,
        customer_id=customer.id,
        customer_name=customer.name,
        csrf_token=None,
    )


def create_auth_session(
    identity_id: int,
    *,
    session: Session,
    ttl_seconds: int,
    now: datetime | None = None,
) -> tuple[str, AuthSession]:
    """Create a fresh opaque DB-backed session and CSRF token; never commits caller session."""
    ref = utc_now() if now is None else now
    raw_token = secrets.token_urlsafe(32)
    csrf_token = secrets.token_urlsafe(32)
    auth_session = AuthSession(
        token_hash=hash_token(raw_token),
        identity_id=identity_id,
        csrf_token=csrf_token,
        created_at=ref,
        expires_at=ref + timedelta(seconds=ttl_seconds),
        revoked_at=None,
    )
    session.add(auth_session)
    session.flush()
    return raw_token, auth_session


def _valid_session_token(raw_token: object) -> TypeGuard[str]:
    return (
        isinstance(raw_token, str)
        and bool(raw_token)
        and raw_token == raw_token.strip()
        and len(raw_token) <= _MAX_TOKEN_LENGTH
    )


def resolve_auth_session(
    raw_token: str | None,
    *,
    session: Session,
    now: datetime | None = None,
) -> AuthContext | None:
    """Resolve an opaque session token and read the live DB Identity role."""
    if not _valid_session_token(raw_token):
        return None
    ref = utc_now() if now is None else now
    row = session.execute(
        select(
            AuthSession.id.label("session_id"),
            AuthSession.csrf_token,
            Identity.id.label("identity_id"),
            Identity.role,
            Customer.id.label("customer_id"),
            Customer.name.label("customer_name"),
        )
        .select_from(AuthSession)
        .join(Identity, AuthSession.identity_id == Identity.id)
        .join(Customer, Identity.customer_id == Customer.id)
        .where(
            AuthSession.token_hash == hash_token(raw_token),
            AuthSession.revoked_at.is_(None),
            AuthSession.expires_at > ref,
        )
    ).first()
    if row is None:
        return None
    return AuthContext(
        authenticated=True,
        local_demo=False,
        role=row.role,
        customer_id=row.customer_id,
        customer_name=row.customer_name,
        csrf_token=row.csrf_token,
        session_id=row.session_id,
        identity_id=row.identity_id,
    )


def revoke_session(
    session_id: int,
    *,
    session: Session,
    now: datetime | None = None,
) -> bool:
    ref = utc_now() if now is None else now
    row = session.get(AuthSession, session_id)
    if row is None or row.revoked_at is not None:
        return False
    row.revoked_at = ref
    session.flush()
    return True


def revoke_session_by_token(
    raw_token: str | None,
    *,
    session: Session,
    now: datetime | None = None,
) -> bool:
    if not _valid_session_token(raw_token):
        return False
    ref = utc_now() if now is None else now
    row = session.scalar(
        select(AuthSession).where(
            AuthSession.token_hash == hash_token(raw_token),
            AuthSession.revoked_at.is_(None),
        )
    )
    if row is None:
        return False
    row.revoked_at = ref
    session.flush()
    return True


def resolve_request_auth(
    cookies: Mapping[str, str],
    *,
    settings: Settings,
    session: Session,
    now: datetime | None = None,
) -> AuthContext:
    """Resolve current request auth from cookies or explicit local demo mode."""
    if settings.local_demo_misconfigured:
        raise AuthConfigurationError("LOCAL_DEMO_MODE cannot be enabled on Vercel.")
    raw_token = cookies.get(settings.session_cookie_name())
    if raw_token is not None:
        resolved = resolve_auth_session(raw_token, session=session, now=now)
        if resolved is not None:
            return resolved
        # An explicitly presented invalid, expired or revoked cookie never falls back.
        return anonymous_context()
    if settings.local_demo_enabled:
        return local_demo_context(session=session, customer_id=settings.demo_customer_id)
    return anonymous_context()


def verify_csrf_token(auth: AuthContext, supplied: str | None) -> bool:
    """Validate X-CSRF-Token in constant time for session-authenticated requests."""
    if auth.local_demo:
        return True
    if (
        not auth.authenticated
        or not auth.csrf_token
        or not isinstance(supplied, str)
        or not supplied
        or len(supplied) > _MAX_TOKEN_LENGTH
    ):
        return False
    return hmac.compare_digest(auth.csrf_token.encode("utf-8"), supplied.encode("utf-8"))


def store_login_state(
    state: str,
    nonce: str,
    code_verifier: str,
    *,
    session: Session,
    ttl_seconds: int,
    now: datetime | None = None,
) -> str:
    """Persist single-use OIDC handshake state and return an opaque browser binding token."""
    ref = utc_now() if now is None else now
    binding_token = secrets.token_urlsafe(32)
    # Opportunistically clear stale login states older than a day.
    session.execute(
        delete(AuthLoginState).where(AuthLoginState.expires_at < ref - timedelta(days=1))
    )
    session.add(
        AuthLoginState(
            state_hash=hash_token(state),
            binding_hash=hash_token(binding_token),
            nonce=nonce,
            code_verifier=code_verifier,
            created_at=ref,
            expires_at=ref + timedelta(seconds=ttl_seconds),
            consumed_at=None,
        )
    )
    session.flush()
    return binding_token


def consume_login_state(
    state: str | None,
    binding_token: str | None,
    *,
    session: Session,
    now: datetime | None = None,
) -> tuple[str, str] | None:
    """Atomically consume a login state once. Returns (nonce, code_verifier) or None.

    Callers should commit the session even when None is returned so failed attempts
    burn the matching unconsumed state and cannot be probed or replayed.
    """
    if (
        not isinstance(state, str)
        or not state
        or len(state) > _MAX_TOKEN_LENGTH
        or not isinstance(binding_token, str)
        or not binding_token
        or len(binding_token) > _MAX_TOKEN_LENGTH
    ):
        return None
    ref = utc_now() if now is None else now
    query = select(AuthLoginState).where(AuthLoginState.state_hash == hash_token(state))
    if session.bind is not None and session.bind.dialect.name == "postgresql":
        query = query.with_for_update()
    row = session.scalar(query)
    if row is None or row.consumed_at is not None or row.expires_at <= ref:
        return None
    row.consumed_at = ref
    session.flush()
    expected_binding = row.binding_hash.encode("utf-8")
    actual_binding = hash_token(binding_token).encode("utf-8")
    if not hmac.compare_digest(expected_binding, actual_binding):
        return None
    return row.nonce, row.code_verifier


def build_oidc_client(
    settings: Settings,
    *,
    transport: httpx2.AsyncBaseTransport | None = None,
) -> Any:
    """Create an Authlib 1.10 Starlette OIDC client with PKCE S256 and bounded timeouts."""
    config_error = settings.oidc_config_error()
    if config_error is not None:
        raise AuthConfigurationError(config_error)
    issuer = settings.normalized_oidc_issuer()
    timeout = httpx2.Timeout(
        settings.oidc_timeout_seconds,
        connect=min(5.0, settings.oidc_timeout_seconds),
    )
    client_kwargs: dict[str, Any] = {
        "scope": settings.oidc_scopes,
        "code_challenge_method": "S256",
        "timeout": timeout,
        "follow_redirects": False,
    }
    if transport is not None:
        client_kwargs["transport"] = transport
    oauth = OAuth()
    oauth.register(
        name=_OIDC_CLIENT_NAME,
        issuer=issuer,
        server_metadata_url=get_well_known_url(issuer, external=True),
        client_id=settings.oidc_client_id.strip(),
        client_secret=settings.oidc_client_secret.get_secret_value(),
        client_kwargs=client_kwargs,
    )
    return oauth.create_client(_OIDC_CLIENT_NAME)


def _safe_display_name(claims: Mapping[str, Any]) -> str | None:
    for key in ("name", "given_name"):
        value = claims.get(key)
        if isinstance(value, str):
            cleaned = value.replace("\x00", "").strip()
            if cleaned:
                return cleaned
    return None


async def exchange_and_verify_oidc_code(
    client: Any,
    *,
    expected_issuer: str,
    expected_client_id: str,
    redirect_uri: str,
    code: str,
    nonce: str,
    code_verifier: str,
) -> tuple[str, str, str | None]:
    """Exchange authorization code via Authlib and strictly verify ID token claims.

    Returns ``(issuer, subject, display_name)``. Raw tokens are discarded and never
    returned to callers or clients. Role claims from the provider are ignored.
    """
    try:
        token = await client.fetch_access_token(
            redirect_uri=redirect_uri,
            code=code,
            code_verifier=code_verifier,
        )
        if not isinstance(token, Mapping) or "id_token" not in token:
            raise OIDCProviderError("Identity provider did not return an ID token.")
        claims = await client.parse_id_token(
            token,
            nonce=nonce,
            claims_options={
                "iss": {"essential": True, "values": [expected_issuer]},
                "aud": {"essential": True, "values": [expected_client_id]},
                "sub": {"essential": True},
            },
            leeway=60,
        )
    except OIDCProviderError:
        raise
    except (OAuthError, JoseError, httpx2.HTTPError, RuntimeError, ValueError) as error:
        logger.warning("OIDC token verification failed (%s).", type(error).__name__)
        raise OIDCProviderError("Could not verify identity provider response.") from error

    if claims is None:
        raise OIDCProviderError("Identity provider did not return valid ID token claims.")
    issuer = claims.get("iss")
    subject = claims.get("sub")
    if issuer != expected_issuer or not isinstance(subject, str) or not subject:
        raise OIDCProviderError("Identity provider returned invalid identity claims.")
    return issuer, subject, _safe_display_name(claims)
