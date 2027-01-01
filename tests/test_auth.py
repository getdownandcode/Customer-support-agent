"""Offline OIDC (Authlib 1.10), session, CSRF, isolation and staff-role tests."""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest
from alembic import command
from alembic.config import Config
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from joserfc import jwt
from joserfc.jwk import KeySet, RSAKey
from sqlalchemy import event, func, select, update
from sqlalchemy.orm import Session, sessionmaker

from app import main
from app.agent import loop
from app.api import auth as auth_api
from app.api import stream
from app.config import PROJECT_ROOT, get_settings
from app.db import get_session
from app.models import (
    AuthLoginState,
    AuthSession,
    Customer,
    Identity,
    IdentityRole,
    Message,
    Order,
    OrderStatus,
    Refund,
    RefundStatus,
)
from app.services.auth import (
    build_oidc_client,
    create_auth_session,
    hash_token,
    resolve_auth_session,
    revoke_session,
    verify_csrf_token,
)
from app.services.identity import provision_identity, set_staff_access

BASE_URL = "https://app.example"
ISSUER = "https://idp.example"
CLIENT_ID = "qb-test-client"
CLIENT_SECRET = "qb-test-secret-not-live"


def _make_rsa_key(kid: str) -> RSAKey:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return RSAKey.import_key(private_key, parameters={"kid": kid, "use": "sig", "alg": "RS256"})


IDP_KEY = _make_rsa_key("idp-key-1")
OTHER_KEY = _make_rsa_key("idp-key-1")
IDP_JWKS = KeySet([IDP_KEY]).as_dict(private=False)


class FakeOIDCProvider:
    """In-process OIDC provider behind httpx2.MockTransport for real Authlib validation."""

    def __init__(self, *, issuer: str = ISSUER, metadata_issuer: str | None = None):
        self.issuer = issuer
        self.metadata_issuer = issuer if metadata_issuer is None else metadata_issuer
        self.auth_codes: dict[str, dict[str, str]] = {}
        self.token_requests: list[dict[str, str]] = []
        self.token_customizer: Callable[[dict[str, Any]], dict[str, Any]] | None = None
        self.id_token_override: str | None = None
        self.omit_id_token: bool = False
        self.signing_key: RSAKey = IDP_KEY
        self.signing_alg: str = "RS256"
        self.fail_token_with: httpx2.Response | Exception | None = None

    def register_code(
        self,
        code: str,
        *,
        auth_url: str,
        sub: str,
        name: str | None = "Test User",
        extra_claims: dict[str, Any] | None = None,
    ) -> dict[str, str]:
        qs = parse_qs(urlsplit(auth_url).query)
        params = {
            "state": qs["state"][0],
            "nonce": qs["nonce"][0],
            "code_challenge": qs["code_challenge"][0],
            "code_challenge_method": qs["code_challenge_method"][0],
            "redirect_uri": qs["redirect_uri"][0],
            "sub": sub,
            "name": name or "",
            "extra_claims": json.dumps(extra_claims or {}),
        }
        self.auth_codes[code] = params
        return params

    def _sign_id_token(self, entry: dict[str, str]) -> str:
        now = int(datetime.now(UTC).timestamp())
        claims: dict[str, Any] = {
            "iss": self.issuer,
            "sub": entry["sub"],
            "aud": CLIENT_ID,
            "exp": now + 300,
            "iat": now,
            "nonce": entry["nonce"],
        }
        if entry["name"]:
            claims["name"] = entry["name"]
        claims.update(json.loads(entry["extra_claims"]))
        if self.token_customizer is not None:
            claims = self.token_customizer(claims)
        if self.signing_alg == "none":
            header = {"alg": "none", "typ": "JWT"}
            h = base64.urlsafe_b64encode(json.dumps(header).encode()).rstrip(b"=").decode()
            p = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
            return f"{h}.{p}."
        return jwt.encode({"alg": self.signing_alg, "kid": "idp-key-1"}, claims, self.signing_key)

    def transport(self) -> httpx2.MockTransport:
        def handler(request: httpx2.Request) -> httpx2.Response:
            if request.url.path == "/.well-known/openid-configuration":
                return httpx2.Response(
                    200,
                    json={
                        "issuer": self.metadata_issuer,
                        "authorization_endpoint": f"{self.issuer.rstrip('/')}/authorize",
                        "token_endpoint": f"{self.issuer.rstrip('/')}/token",
                        "jwks_uri": f"{self.issuer.rstrip('/')}/jwks",
                        "id_token_signing_alg_values_supported": ["RS256"],
                    },
                )
            if request.url.path == "/jwks":
                return httpx2.Response(200, json=IDP_JWKS)
            if request.url.path == "/token":
                if isinstance(self.fail_token_with, Exception):
                    raise self.fail_token_with
                if isinstance(self.fail_token_with, httpx2.Response):
                    return self.fail_token_with
                form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
                self.token_requests.append(form)
                code = form.get("code", "")
                entry = self.auth_codes.get(code)
                if entry is None:
                    return httpx2.Response(400, json={"error": "invalid_grant"})
                verifier = form.get("code_verifier", "")
                challenge = (
                    base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
                    .rstrip(b"=")
                    .decode()
                )
                if challenge != entry["code_challenge"]:
                    return httpx2.Response(400, json={"error": "invalid_grant"})
                payload: dict[str, Any] = {
                    "access_token": "raw-provider-access-token-secret",
                    "refresh_token": "raw-provider-refresh-token-secret",
                    "token_type": "Bearer",
                    "expires_in": 300,
                }
                if not self.omit_id_token:
                    payload["id_token"] = (
                        self.id_token_override
                        if self.id_token_override is not None
                        else self._sign_id_token(entry)
                    )
                return httpx2.Response(200, json=payload)
            return httpx2.Response(404)

        return httpx2.MockTransport(handler)


@pytest.fixture
def oidc_env(monkeypatch):
    monkeypatch.setenv("VERCEL", "1")
    monkeypatch.setenv("PUBLIC_BASE_URL", BASE_URL)
    monkeypatch.setenv("OIDC_ISSUER", ISSUER)
    monkeypatch.setenv("OIDC_CLIENT_ID", CLIENT_ID)
    monkeypatch.setenv("OIDC_CLIENT_SECRET", CLIENT_SECRET)
    get_settings.cache_clear()


@pytest.fixture
def provider(monkeypatch):
    fake = FakeOIDCProvider()
    monkeypatch.setattr(
        auth_api,
        "get_oidc_client",
        lambda settings: build_oidc_client(settings, transport=fake.transport()),
    )
    return fake


@pytest.fixture
def hosted_client(oidc_env, provider, monkeypatch, engine, session):
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(stream, "get_session_factory", lambda: factory)
    monkeypatch.setattr(main, "get_engine", lambda: engine)

    def request_session():
        with Session(engine, expire_on_commit=False) as db, db.begin():
            yield db

    app = main.create_app()
    app.dependency_overrides[get_session] = request_session
    with TestClient(app, base_url=BASE_URL, follow_redirects=False) as client:
        yield client


def _login_as(
    client: TestClient,
    provider: FakeOIDCProvider,
    *,
    sub: str,
    name: str = "New Diner",
    code: str | None = None,
    extra_claims: dict[str, Any] | None = None,
) -> tuple[Any, dict[str, str]]:
    start = client.get("/auth/login", headers={"Host": "evil.example", "X-Forwarded-Host": "evil"})
    assert start.status_code == 302
    auth_url = start.headers["location"]
    auth_code = code or f"code-{sub}"
    params = provider.register_code(
        auth_code,
        auth_url=auth_url,
        sub=sub,
        name=name,
        extra_claims=extra_claims,
    )
    callback = client.get(f"/auth/callback?code={auth_code}&state={params['state']}")
    return callback, params


def _session_cookie(engine, *, issuer: str, subject: str, customer_id: int, staff: bool = False):
    with Session(engine) as db, db.begin():
        identity = provision_identity(
            issuer, subject, customer_id=customer_id, staff=staff, session=db
        )
        raw_token, auth_session = create_auth_session(identity.id, session=db, ttl_seconds=3600)
        return raw_token, auth_session.csrf_token, auth_session.id


def test_session_context_uses_one_narrow_query_and_live_identity(session, engine, reference_time):
    identity = provision_identity(ISSUER, "context", customer_id=1, staff=True, session=session)
    token, auth_session = create_auth_session(
        identity.id, session=session, ttl_seconds=60, now=reference_time
    )
    session.commit()
    # An already cached ORM role must not hide a live change in the database.
    session.execute(
        update(Identity)
        .where(Identity.id == identity.id)
        .values(role=IdentityRole.CUSTOMER)
        .execution_options(synchronize_session=False)
    )
    assert identity.role == IdentityRole.STAFF
    columns = []

    def capture(_conn, cursor, _statement, _parameters, _context, _executemany):
        columns.append(tuple(column[0] for column in cursor.description))

    event.listen(engine, "after_cursor_execute", capture)
    try:
        resolved = resolve_auth_session(token, session=session, now=reference_time)
    finally:
        event.remove(engine, "after_cursor_execute", capture)

    assert columns == [
        ("session_id", "csrf_token", "identity_id", "role", "customer_id", "customer_name")
    ]
    assert resolved is not None and resolved.authenticated and not resolved.is_staff
    assert resolved.role == IdentityRole.CUSTOMER
    assert resolved.session_id == auth_session.id
    assert resolved.identity_id == identity.id
    assert resolved.customer_id == 1
    assert resolved.customer_name == session.get(Customer, 1).name
    assert verify_csrf_token(resolved, auth_session.csrf_token)
    assert not verify_csrf_token(resolved, "wrong")
    assert (
        resolve_auth_session(token, session=session, now=reference_time + timedelta(seconds=60))
        is None
    )
    assert revoke_session(auth_session.id, session=session, now=reference_time)
    assert resolve_auth_session(token, session=session, now=reference_time) is None


def test_auth_me_contract_for_anonymous_local_demo_and_misconfigured(monkeypatch, engine, session):
    monkeypatch.setattr(main, "get_engine", lambda: engine)

    def request_session():
        with Session(engine, expire_on_commit=False) as db, db.begin():
            yield db

    app = main.create_app()
    app.dependency_overrides[get_session] = request_session

    # Unconfigured local mode fails closed on APIs and reports auth_configured=false on /me.
    with TestClient(app, base_url=BASE_URL) as client:
        me = client.get("/api/auth/me")
        assert me.status_code == 200
        assert me.headers["Cache-Control"] == "no-store"
        assert me.json() == {
            "authenticated": False,
            "local_demo": False,
            "role": None,
            "customer": None,
            "csrf_token": None,
            "login_url": "/auth/login",
            "auth_configured": False,
        }
        assert client.get("/api/orders").status_code == 503
        assert client.get("/admin").status_code == 503

    # Explicit LOCAL_DEMO_MODE=1 works off Vercel only.
    monkeypatch.setenv("LOCAL_DEMO_MODE", "1")
    get_settings.cache_clear()
    with TestClient(app, base_url="http://localhost:8000") as client:
        me = client.get("/api/auth/me")
        assert me.status_code == 200
        assert me.json() == {
            "authenticated": True,
            "local_demo": True,
            "role": "staff",
            "customer": {"id": 1, "name": "Aarav"},
            "csrf_token": None,
            "login_url": "/auth/login",
            "auth_configured": False,
        }
        assert client.get("/api/orders").status_code == 200
        assert client.get("/admin").status_code == 200
        assert client.post("/api/auth/logout").json() == {"ok": True}

    # LOCAL_DEMO_MODE=1 on Vercel fails closed everywhere except /health.
    monkeypatch.setenv("VERCEL", "1")
    get_settings.cache_clear()
    with TestClient(app, base_url=BASE_URL) as client:
        assert client.get("/health").status_code == 200
        assert client.get("/api/auth/me").status_code == 503
        assert client.get("/api/orders").status_code == 503
        assert client.get("/").status_code == 503


def test_full_oidc_login_creates_distinct_customer_ignores_role_claims_and_hides_tokens(
    hosted_client, provider, engine
):
    callback, params = _login_as(
        hosted_client,
        provider,
        sub="alice-sub",
        name="Alice",
        extra_claims={"role": "staff", "roles": ["admin"], "groups": ["staff"]},
    )
    assert params["redirect_uri"] == f"{BASE_URL}/auth/callback"
    assert params["code_challenge_method"] == "S256"
    assert callback.status_code == 303
    assert callback.headers["location"] == "/"
    assert callback.headers["Cache-Control"] == "no-store"
    assert "raw-provider" not in callback.text
    assert "raw-provider" not in str(callback.headers)

    # Binding cookie is cleared; session cookie is secure, HttpOnly, SameSite=Lax, Path=/.
    set_cookies = callback.headers.get_list("set-cookie")
    session_header = next(h for h in set_cookies if h.startswith("__Host-qb_session="))
    for attr in ("HttpOnly", "Secure", "SameSite=lax", "Path=/"):
        assert attr.lower() in session_header.lower()
    raw_session = session_header.split(";", 1)[0].split("=", 1)[1]

    me = hosted_client.get("/api/auth/me")
    assert me.status_code == 200
    assert me.headers["Cache-Control"] == "no-store"
    body = me.json()
    assert body["authenticated"] is True
    assert body["local_demo"] is False
    assert body["role"] == "customer"
    assert body["customer"]["id"] != 1
    assert body["customer"]["name"] == "Alice"
    assert isinstance(body["csrf_token"], str) and len(body["csrf_token"]) >= 20
    assert "raw-provider" not in me.text

    # DB stores only the SHA-256 hash, never the raw opaque session token.
    with Session(engine) as db:
        stored = db.scalar(select(AuthSession))
        assert stored is not None
        assert stored.token_hash == hash_token(raw_session)
        assert stored.token_hash != raw_session
        assert db.scalar(select(Identity).where(Identity.subject == "alice-sub")).role == (
            IdentityRole.CUSTOMER
        )
        assert db.scalar(select(Customer).where(Customer.id == body["customer"]["id"])) is not None

    # Repeat login resolves the same customer.
    alice_id = body["customer"]["id"]
    callback2, _ = _login_as(hosted_client, provider, sub="alice-sub", name="Alice Renamed")
    assert callback2.status_code == 303
    assert hosted_client.get("/api/auth/me").json()["customer"]["id"] == alice_id

    # A different verified subject gets another distinct customer account.
    callback3, _ = _login_as(hosted_client, provider, sub="bob-sub", name="Bob")
    assert callback3.status_code == 303
    bob_id = hosted_client.get("/api/auth/me").json()["customer"]["id"]
    assert bob_id not in {1, alice_id}


def test_oidc_cancellation_and_invalid_state_binding_replay_expiry_fail_closed(
    hosted_client, provider, engine
):
    # Provider cancellation creates no identity or session.
    cancelled = hosted_client.get("/auth/callback?error=access_denied&state=any")
    assert cancelled.status_code == 400
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(Identity)) == 0
        assert db.scalar(select(func.count()).select_from(AuthSession)) == 0

    # Wrong binding cookie burns the state and creates nothing.
    start = hosted_client.get("/auth/login")
    params = provider.register_code("c1", auth_url=start.headers["location"], sub="eve")
    with TestClient(hosted_client.app, base_url=BASE_URL, follow_redirects=False) as other:
        other.cookies.set("qb_oidc_binding", "forged-binding")
        bad = other.get(f"/auth/callback?code=c1&state={params['state']}")
        assert bad.status_code == 400
    # Even the legitimate browser cannot reuse the burned state!
    replayed = hosted_client.get(f"/auth/callback?code=c1&state={params['state']}")
    assert replayed.status_code == 400

    # Replay of a successfully consumed state fails.
    ok, ok_params = _login_as(hosted_client, provider, sub="good-user", code="c-ok")
    assert ok.status_code == 303
    replay = hosted_client.get(f"/auth/callback?code=c-ok&state={ok_params['state']}")
    assert replay.status_code == 400

    # Expired login state row fails.
    start2 = hosted_client.get("/auth/login")
    exp_params = provider.register_code("c-exp", auth_url=start2.headers["location"], sub="late")
    with Session(engine) as db, db.begin():
        state_row = db.scalar(
            select(AuthLoginState).where(
                AuthLoginState.state_hash == hash_token(exp_params["state"])
            )
        )
        state_row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    expired = hosted_client.get(f"/auth/callback?code=c-exp&state={exp_params['state']}")
    assert expired.status_code == 400
    with Session(engine) as db:
        assert db.scalar(select(Identity).where(Identity.subject == "late")) is None


@pytest.mark.parametrize(
    "case",
    [
        "wrong_metadata_issuer",
        "wrong_iss",
        "wrong_aud",
        "wrong_nonce",
        "expired_exp",
        "bad_signature",
        "alg_none",
        "missing_id_token",
        "provider_timeout",
    ],
)
def test_oidc_token_validation_failures_create_no_identity_or_session(
    hosted_client, provider, engine, case
):
    if case == "wrong_metadata_issuer":
        provider.metadata_issuer = "https://wrong-idp.example"
        assert hosted_client.get("/auth/login").status_code == 502
        return
    if case == "wrong_iss":
        provider.token_customizer = lambda c: {**c, "iss": "https://other.example"}
    elif case == "wrong_aud":
        provider.token_customizer = lambda c: {**c, "aud": "some-other-client"}
    elif case == "wrong_nonce":
        provider.token_customizer = lambda c: {**c, "nonce": "wrong-nonce"}
    elif case == "expired_exp":
        provider.token_customizer = lambda c: {**c, "exp": int(datetime.now(UTC).timestamp()) - 300}
    elif case == "bad_signature":
        provider.signing_key = OTHER_KEY
    elif case == "alg_none":
        provider.signing_alg = "none"
    elif case == "missing_id_token":
        provider.omit_id_token = True
    elif case == "provider_timeout":
        provider.fail_token_with = httpx2.ReadTimeout("timed out")

    callback, _ = _login_as(hosted_client, provider, sub=f"bad-{case}")
    assert callback.status_code == 401
    assert "raw-provider" not in callback.text
    assert CLIENT_SECRET not in callback.text
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(Identity)) == 0
        assert db.scalar(select(func.count()).select_from(AuthSession)) == 0


def test_session_fixation_expiry_and_logout_csrf(hosted_client, provider, engine):
    # Create an existing valid session cookie.
    old_raw, old_csrf, old_id = _session_cookie(
        engine, issuer=ISSUER, subject="old-sub", customer_id=1
    )
    cookie_name = get_settings().session_cookie_name()
    hosted_client.cookies.set(cookie_name, old_raw)
    assert hosted_client.get("/api/orders", headers={"X-CSRF-Token": old_csrf}).status_code == 200

    # Logging in rotates to a brand-new session and revokes the pre-existing session.
    callback, _ = _login_as(hosted_client, provider, sub="new-sub", name="Fresh")
    assert callback.status_code == 303
    new_me = hosted_client.get("/api/auth/me").json()
    assert new_me["customer"]["name"] == "Fresh"
    assert new_me["csrf_token"] != old_csrf
    with Session(engine) as db:
        assert db.get(AuthSession, old_id).revoked_at is not None

    # Old session token is immediately rejected.
    with TestClient(hosted_client.app, base_url=BASE_URL) as old_client:
        old_client.cookies.set(cookie_name, old_raw)
        assert old_client.get("/api/orders").status_code == 401

    # Logout without/with wrong CSRF fails with 403 and preserves session.
    assert hosted_client.post("/api/auth/logout").status_code == 403
    assert (
        hosted_client.post("/api/auth/logout", headers={"X-CSRF-Token": "wrong"}).status_code == 403
    )
    assert (
        hosted_client.get("/api/orders", headers={"X-CSRF-Token": new_me["csrf_token"]}).status_code
        == 200
    )

    # Valid CSRF revokes the session and clears cookie.
    new_session_header = next(
        h for h in callback.headers.get_list("set-cookie") if h.startswith(f"{cookie_name}=")
    )
    new_raw = new_session_header.split(";", 1)[0].split("=", 1)[1]
    out = hosted_client.post("/api/auth/logout", headers={"X-CSRF-Token": new_me["csrf_token"]})
    assert out.status_code == 200 and out.json() == {"ok": True}
    assert hosted_client.get("/api/orders").status_code == 401
    with TestClient(hosted_client.app, base_url=BASE_URL) as replay_client:
        replay_client.cookies.set(cookie_name, new_raw)
        assert replay_client.get("/api/orders").status_code == 401

    # Expired session returns 401.
    exp_raw, _, exp_id = _session_cookie(engine, issuer=ISSUER, subject="exp-sub", customer_id=1)
    with Session(engine) as db, db.begin():
        db.get(AuthSession, exp_id).expires_at = datetime.now(UTC) - timedelta(seconds=1)
    with TestClient(hosted_client.app, base_url=BASE_URL) as exp_client:
        exp_client.cookies.set(cookie_name, exp_raw)
        assert exp_client.get("/api/orders").status_code == 401
        assert exp_client.get("/api/auth/me").json()["authenticated"] is False


def test_same_session_csrf_required_on_all_unsafe_endpoints(hosted_client, monkeypatch, engine):
    with Session(engine) as db, db.begin():
        db.add(Refund(order_id=1004, amount=450, reason="wrong", status=RefundStatus.PENDING))
    raw, csrf, _ = _session_cookie(
        engine, issuer=ISSUER, subject="staff-csrf", customer_id=1, staff=True
    )
    cookie_name = get_settings().session_cookie_name()
    hosted_client.cookies.set(cookie_name, raw)

    monkeypatch.setattr(
        loop, "OpenAICompatibleClient", lambda: pytest.fail("CSRF failure invoked LLM")
    )
    chat_body = {"conversation_id": "csrf-check", "message": "Hello"}
    for path, body in (
        ("/api/chat", chat_body),
        ("/api/chat/stream", chat_body),
        ("/api/admin/refunds/1", {"decision": "approved"}),
        ("/api/auth/logout", None),
    ):
        missing = hosted_client.post(path, json=body) if body else hosted_client.post(path)
        assert missing.status_code == 403, path
        assert missing.headers["content-type"].startswith("application/json")
        wrong = (
            hosted_client.post(path, json=body, headers={"X-CSRF-Token": "wrong"})
            if body
            else hosted_client.post(path, headers={"X-CSRF-Token": "wrong"})
        )
        assert wrong.status_code == 403, path

    # Nothing mutated.
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(Message)) == 0
        assert db.get(Refund, 1).status == RefundStatus.PENDING

    # Valid CSRF succeeds on admin decision.
    ok = hosted_client.post(
        "/api/admin/refunds/1",
        json={"decision": "approved"},
        headers={"X-CSRF-Token": csrf},
    )
    assert ok.status_code == 200 and ok.json()["ok"] is True


def test_two_customer_isolation_across_json_history_and_sse(hosted_client, monkeypatch, engine):
    cookie_name = get_settings().session_cookie_name()
    token_a, csrf_a, _ = _session_cookie(engine, issuer=ISSUER, subject="cust-a", customer_id=1)
    token_b, csrf_b, _ = _session_cookie(engine, issuer=ISSUER, subject="cust-b", customer_id=2)

    seen_prompts: list[str] = []

    class FakeLLM:
        def __init__(self, responses):
            self.responses = iter(responses)

        def complete(self, messages, _tools):
            seen_prompts.append(json.dumps(messages))
            return next(self.responses)

    # Customer A writes a private message in shared conversation ID.
    monkeypatch.setattr(
        loop, "OpenAICompatibleClient", lambda: FakeLLM([{"content": "Aarav secret note"}])
    )
    with TestClient(hosted_client.app, base_url=BASE_URL) as client_a:
        client_a.cookies.set(cookie_name, token_a)
        assert (
            client_a.post(
                "/api/chat",
                json={"conversation_id": "shared-conv", "message": "My secret is alpha"},
                headers={"X-CSRF-Token": csrf_a},
            ).status_code
            == 200
        )
        orders_a = client_a.get(
            "/api/orders?customer_id=2", headers={"X-Customer-Id": "2", "X-CSRF-Token": csrf_a}
        ).json()
        assert {o["customer_id"] for o in orders_a} == {1}

    # Customer B cannot see A's orders, history, or order 1003 via JSON or SSE.
    monkeypatch.setattr(
        loop,
        "OpenAICompatibleClient",
        lambda: FakeLLM(
            [
                {
                    "tool_calls": [
                        {
                            "id": "tc1",
                            "type": "function",
                            "function": {"name": "get_order", "arguments": '{"order_id": 1003}'},
                        }
                    ]
                },
                {"content": "Not found."},
            ]
        ),
    )
    with TestClient(hosted_client.app, base_url=BASE_URL) as client_b:
        client_b.cookies.set(cookie_name, token_b)
        orders_b = client_b.get(
            "/api/orders?customer_id=1", headers={"X-Customer-Id": "1", "X-CSRF-Token": csrf_b}
        ).json()
        assert {o["id"] for o in orders_b} == {2001}
        assert client_b.get("/api/chat/shared-conv", headers={"X-CSRF-Token": csrf_b}).json() == []

        sse = client_b.post(
            "/api/chat/stream?customer_id=1",
            json={"conversation_id": "shared-conv", "message": "Show order 1003"},
            headers={"X-CSRF-Token": csrf_b, "X-Customer-Id": "1"},
        )
        assert sse.status_code == 200
        assert "alpha" not in sse.text
        assert "Masala dosa" not in sse.text
        assert "Masala dosa" not in "\n".join(seen_prompts)
        assert "alpha" not in "\n".join(seen_prompts[1:])
        assert (
            client_b.post(
                "/api/chat",
                json={"conversation_id": "x", "message": "hi", "customer_id": 1},
                headers={"X-CSRF-Token": csrf_b},
            ).status_code
            == 422
        )

    # Order 1003 remains untouched.
    with Session(engine) as db:
        assert db.get(Order, 1003).status == OrderStatus.PLACED


@pytest.mark.parametrize(
    "alias",
    [
        "/admin",
        "/admin/",
        "/admin.html",
        "/admin.html/",
        "/admin.js",
        "//admin.html",
        "/./admin.html",
        "/fonts/../admin.html",
        "/%61dmin.html",
        "/%2561dmin.html",
        "/ADMIN.HTML",
        "/%2e%2e/admin.html",
        "/%5cadmin.html",
    ],
)
def test_admin_pages_and_aliases_require_staff_role(hosted_client, engine, alias):
    cookie_name = get_settings().session_cookie_name()
    target = f"{BASE_URL}{alias}"
    anon = hosted_client.get(target, headers={"Accept": "text/html"})
    assert anon.status_code == 401
    assert anon.headers["Cache-Control"] == "no-store"
    assert "refunds-list" not in anon.text

    cust_raw, _, _ = _session_cookie(engine, issuer=ISSUER, subject="plain-cust", customer_id=1)
    with TestClient(hosted_client.app, base_url=BASE_URL) as cust_client:
        cust_client.cookies.set(cookie_name, cust_raw)
        resp = cust_client.get(target, headers={"Accept": "text/html"})
        assert resp.status_code == 403
        assert resp.headers["Cache-Control"] == "no-store"
        assert "refunds-list" not in resp.text


def test_null_byte_path_rejected_and_live_staff_revocation_takes_effect_immediately(
    hosted_client, engine
):
    cookie_name = get_settings().session_cookie_name()
    assert hosted_client.get("/admin.html%00.css").status_code == 400

    staff_raw, _, _ = _session_cookie(
        engine, issuer=ISSUER, subject="revoked-staff", customer_id=1, staff=True
    )
    hosted_client.cookies.set(cookie_name, staff_raw)
    assert hosted_client.get("/admin").status_code == 200
    assert hosted_client.get("/admin.html").status_code == 200
    assert hosted_client.get("/admin.js").status_code == 200
    assert hosted_client.get("/api/admin/refunds").status_code == 200
    assert hosted_client.get("/api/admin/tickets").status_code == 200

    # Revoke staff role in DB; existing session immediately loses admin access.
    with Session(engine) as db, db.begin():
        set_staff_access(ISSUER, "revoked-staff", staff=False, session=db)

    assert hosted_client.get("/api/admin/refunds").status_code == 403
    assert hosted_client.get("/admin.html").status_code == 403
    assert hosted_client.get("/admin.js").status_code == 403
    # Customer endpoints remain accessible for that same customer session.
    headers = {"X-CSRF-Token": hosted_client.get("/api/auth/me").json()["csrf_token"]}
    assert hosted_client.get("/api/orders", headers=headers).status_code == 200


def test_migration_0003_upgrades_from_0002_preserving_data(engine):
    cfg = Config()
    cfg.set_main_option("script_location", str(PROJECT_ROOT / "migrations"))
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, "0002_identity_sequence")
        conn.execute(Customer.__table__.insert().values(id=1, name="Keep"))
        command.upgrade(cfg, "head")
    with Session(engine) as db:
        assert db.get(Customer, 1).name == "Keep"
        assert db.scalar(select(func.count()).select_from(AuthSession)) == 0
        assert db.scalar(select(func.count()).select_from(AuthLoginState)) == 0


def test_trailing_slash_issuer_signs_in_and_maps_exact_claim(hosted_client, monkeypatch, engine):
    issuer = ISSUER + "/"
    monkeypatch.setenv("OIDC_ISSUER", issuer)
    get_settings.cache_clear()
    provider = FakeOIDCProvider(issuer=issuer)
    monkeypatch.setattr(
        auth_api,
        "get_oidc_client",
        lambda settings: build_oidc_client(settings, transport=provider.transport()),
    )
    callback, _ = _login_as(hosted_client, provider, sub="slash-issuer")
    assert callback.status_code == 303
    assert hosted_client.get("/api/auth/me").json()["authenticated"] is True
    with Session(engine) as db:
        identity = db.scalar(select(Identity).where(Identity.subject == "slash-issuer"))
        assert identity.issuer == issuer


def test_auth_transactions_run_outside_async_event_loop(hosted_client, provider, monkeypatch):
    import asyncio

    from app import access

    called = []

    def outside_loop(name, original):
        def wrapper(*args, **kwargs):
            with pytest.raises(RuntimeError, match="no running event loop"):
                asyncio.get_running_loop()
            called.append(name)
            return original(*args, **kwargs)

        return wrapper

    for name in ("store_login_state", "consume_login_state", "resolve_identity"):
        monkeypatch.setattr(auth_api, name, outside_loop(name, getattr(auth_api, name)))
    monkeypatch.setattr(
        access, "resolve_request_auth", outside_loop("guard", access.resolve_request_auth)
    )
    callback, _ = _login_as(hosted_client, provider, sub="worker-transactions")
    assert callback.status_code == 303
    headers = {"X-CSRF-Token": hosted_client.get("/api/auth/me").json()["csrf_token"]}
    assert hosted_client.get("/api/orders", headers=headers).status_code == 200
    assert set(called) == {"store_login_state", "consume_login_state", "resolve_identity", "guard"}


@pytest.mark.parametrize("path", ["/api/orders", "/api/chat/shared-conv"])
def test_tab_bound_reads_reject_a_previous_customer_session(hosted_client, engine, path):
    cookie = get_settings().session_cookie_name()
    _, prior_csrf, _ = _session_cookie(engine, issuer=ISSUER, subject="tab-a", customer_id=1)
    current, current_csrf, _ = _session_cookie(
        engine, issuer=ISSUER, subject="tab-b", customer_id=2
    )
    hosted_client.cookies.set(cookie, current)
    for headers in ({}, {"X-CSRF-Token": prior_csrf}):
        blocked = hosted_client.get(path, headers=headers)
        assert blocked.status_code == 401 and "no-store" in blocked.headers["cache-control"]
        assert blocked.json() == {"detail": "Session changed. Refresh your session."}
    own = hosted_client.get(path, headers={"X-CSRF-Token": current_csrf})
    assert own.status_code == 200 and "no-store" in own.headers["cache-control"]
    assert (
        ([o["id"] for o in own.json()] == [2001]) if path == "/api/orders" else (own.json() == [])
    )
