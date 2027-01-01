import json
import tomllib
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from app import db, main
from app.agent import loop
from app.agent.llm import LLMRequestError, OpenAICompatibleClient
from app.api import stream
from app.config import PROJECT_ROOT, Settings, get_settings
from app.models import Customer, DocChunk, Message, Order, OrderStatus, Refund, Ticket
from app.rag.ingest import EmbeddingError, GeminiEmbedder
from app.services.auth import create_auth_session
from app.services.identity import provision_identity
from scripts import prepare_vercel

BASE_URL = "https://demo.example"
ISSUER = "https://idp.example"
CLIENT_ID = "quickbite-client"
CLIENT_SECRET = "test-client-secret-not-live"


@pytest.fixture(autouse=True)
def fresh_database_factories():
    db.get_engine.cache_clear()
    db.get_session_factory.cache_clear()
    yield
    db.get_engine.cache_clear()
    db.get_session_factory.cache_clear()


@pytest.fixture
def hosted(monkeypatch):
    monkeypatch.setenv("VERCEL", "1")
    monkeypatch.setenv("PUBLIC_BASE_URL", BASE_URL)
    monkeypatch.setenv("OIDC_ISSUER", ISSUER)
    monkeypatch.setenv("OIDC_CLIENT_ID", CLIENT_ID)
    monkeypatch.setenv("OIDC_CLIENT_SECRET", CLIENT_SECRET)
    get_settings.cache_clear()


class FakeEmbedder:
    def __init__(self):
        self.calls = 0

    def encode(self, sentences, **_kwargs):
        self.calls += 1
        return [[1.0] + [0.0] * 383 for _ in sentences]


def test_vercel_configuration_keeps_runtime_files_and_excludes_secrets():
    config = json.loads((PROJECT_ROOT / "vercel.json").read_text())
    project = tomllib.loads((PROJECT_ROOT / "pyproject.toml").read_text())
    assert config["framework"] == "fastapi"
    assert config["functions"]["app/main.py"]["maxDuration"] == 300
    assert project["tool"]["vercel"]["entrypoint"] == "app.main:app"
    assert project["tool"]["vercel"]["fastapi"]["static"]["cdn"] is False
    ignored = (PROJECT_ROOT / ".vercelignore").read_text().splitlines()
    assert ".env*" in ignored and ".venv/" in ignored
    assert "web/" not in ignored and "docs/" not in ignored and "app/" not in ignored
    assert (PROJECT_ROOT / ".python-version").read_text().strip() == "3.12"


@pytest.mark.parametrize("scheme", ["postgresql://", "postgres://", "postgresql+psycopg://"])
def test_provider_urls_use_psycopg3_without_altering_credentials(scheme):
    suffix = "user:p%40ss%3Aword@db.example/demo?sslmode=require&channel_binding=require"
    settings = Settings(database_url=scheme + suffix, _env_file=None)
    assert settings.database_url == "postgresql+psycopg://" + suffix


@pytest.mark.parametrize("url", [None, "sqlite://"])
def test_hosted_database_requires_an_explicit_postgres_url(hosted, monkeypatch, url):
    if url is not None:
        monkeypatch.setenv("DATABASE_URL", url)
        get_settings.cache_clear()
    with pytest.raises(ValueError, match="explicit PostgreSQL"):
        db.get_engine()


def test_hosted_database_uses_no_idle_pool_and_bounded_connections(hosted, monkeypatch):
    captured = {}

    def create(url, **kwargs):
        captured.update(url=url, **kwargs)
        return SimpleNamespace()

    monkeypatch.setenv("DATABASE_URL", "postgresql://demo:fake@db.example/demo?sslmode=require")
    get_settings.cache_clear()
    monkeypatch.setattr(db, "create_engine", create)
    db.get_engine()
    assert captured["poolclass"] is NullPool
    assert captured["connect_args"] == {"connect_timeout": 5, "prepare_threshold": None}


@pytest.mark.parametrize(
    "query",
    ["", "?sslmode=", "?sslmode=disable", "?sslmode=prefer", "?sslmode=require&sslmode=disable"],
)
def test_hosted_database_rejects_missing_or_ambiguous_tls(hosted, monkeypatch, query):
    monkeypatch.setenv("DATABASE_URL", "postgresql://demo:fake@db.example/demo" + query)
    get_settings.cache_clear()
    monkeypatch.setattr(
        db, "create_engine", lambda *_a, **_kw: pytest.fail("Accepted insecure URL")
    )
    with pytest.raises(ValueError, match="sslmode"):
        db.get_engine()


@pytest.mark.parametrize("mode", ["require", "verify-ca", "verify-full"])
def test_hosted_tls_modes_are_accepted(mode):
    url = f"postgresql+psycopg://demo:fake@db.example/demo?sslmode={mode}"
    assert Settings(database_url=url, _env_file=None).hosted_database_url() == url


def test_hosted_transactions_limit_statement_and_lock_waits(hosted, monkeypatch, engine):
    if engine.dialect.name != "postgresql":
        pytest.skip("PostgreSQL transaction settings")
    # Restore the patched function before the autouse cache cleanup.
    with monkeypatch.context() as patch:
        patch.setattr(db, "get_engine", lambda: engine)
        factory = db.get_session_factory()
        with factory.begin() as session:
            assert session.scalar(text("SHOW statement_timeout")) == "15s"
            assert session.scalar(text("SHOW lock_timeout")) == "5s"


@pytest.mark.parametrize(
    "path", ["/admin", "/admin.html", "/admin.js", "/api/orders", "/api/admin/refunds"]
)
def test_hosted_protected_routes_denied_before_any_database_work_for_anon_session(
    hosted, monkeypatch, path
):
    monkeypatch.setattr(main, "get_engine", lambda: pytest.fail("Unexpected database access"))
    with TestClient(main.create_app(), base_url=BASE_URL) as client:
        response = client.get(path)
    assert response.status_code == 401
    assert response.headers["Cache-Control"] == "no-store"


def test_hosted_deprecated_basic_password_does_not_grant_access(hosted, monkeypatch):
    monkeypatch.setenv("DEMO_ACCESS_PASSWORD", "test-demo-password-for-hosting")
    get_settings.cache_clear()
    with TestClient(main.create_app(), base_url=BASE_URL) as client:
        response = client.get("/api/orders", auth=("quickbite", "test-demo-password-for-hosting"))
    assert response.status_code == 401


@pytest.mark.parametrize("missing", ["PUBLIC_BASE_URL", "OIDC_ISSUER", "OIDC_CLIENT_SECRET"])
def test_hosted_access_fails_closed_when_oidc_is_not_configured(hosted, monkeypatch, missing):
    monkeypatch.delenv(missing)
    get_settings.cache_clear()
    with TestClient(main.create_app(), base_url=BASE_URL) as client:
        assert client.get("/api/orders").status_code == 503
        assert client.get("/admin").status_code == 503
        assert client.get("/auth/login").status_code == 503
        me = client.get("/api/auth/me")
        assert me.status_code == 200
        assert me.json()["authenticated"] is False
        assert me.json()["auth_configured"] is False


def test_hosted_rejects_local_demo_mode(hosted, monkeypatch):
    monkeypatch.setenv("LOCAL_DEMO_MODE", "1")
    get_settings.cache_clear()
    with TestClient(main.create_app(), base_url=BASE_URL) as client:
        assert client.get("/").status_code == 503
        assert client.get("/api/auth/me").status_code == 503
        assert client.get("/api/orders").status_code == 503


def test_hosted_cold_start_and_public_assets_make_no_database_or_embedding_calls(
    hosted, monkeypatch
):
    monkeypatch.setattr(main, "get_engine", lambda: pytest.fail("Cold start touched database"))
    monkeypatch.setattr(main, "ingest_policies", lambda **_kw: pytest.fail("Cold start indexed"))
    with TestClient(main.create_app(), base_url=BASE_URL) as client:
        for path in (
            "/",
            "/index.html",
            "/styles.css",
            "/fonts/inter-latin-wght-normal.woff2",
        ):
            assert client.get(path).status_code == 200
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
            "auth_configured": True,
        }


def test_health_stays_public_and_reports_connectivity_only(hosted, monkeypatch, engine):
    monkeypatch.setattr(main, "get_engine", lambda: engine)
    with TestClient(main.create_app(), base_url=BASE_URL) as client:
        assert client.get("/health").json() == {"status": "ok", "database": "ok"}


def test_hosted_session_and_csrf_preserve_sse_and_committed_history(
    hosted, monkeypatch, session, engine
):
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(stream, "get_session_factory", lambda: factory)
    monkeypatch.setattr(
        loop,
        "OpenAICompatibleClient",
        lambda: SimpleNamespace(complete=lambda *_a: {"content": "Ready"}),
    )
    identity = provision_identity(ISSUER, "hosted-sub", customer_id=1, session=session)
    raw_token, auth_session = create_auth_session(identity.id, session=session, ttl_seconds=3600)
    session.commit()
    cookie_name = get_settings().session_cookie_name()
    payload = {"conversation_id": "vercel-sse", "message": "Hello"}
    with monkeypatch.context() as patch:
        patch.setattr(db, "get_session_factory", lambda: factory)
        with TestClient(main.create_app(), base_url=BASE_URL) as client:
            assert client.post("/api/chat/stream", json=payload).status_code == 401
            client.cookies.set(cookie_name, raw_token)
            assert client.post("/api/chat/stream", json=payload).status_code == 403
            result = client.post(
                "/api/chat/stream",
                json=payload,
                headers={"X-CSRF-Token": auth_session.csrf_token},
            )
    assert result.status_code == 200
    assert result.headers["Content-Type"].startswith("text/event-stream")
    assert "event: status\n" in result.text
    assert result.text.count("event: result\n") == 1
    assert '"reply": "Ready"' in result.text
    with Session(engine) as check:
        assert check.scalar(select(func.count()).select_from(Message)) == 2


@pytest.mark.parametrize("kind,timeout", [("chat", 15.0), ("embedding", 10.0)])
def test_hosted_providers_have_short_timeouts_and_do_not_retry(hosted, monkeypatch, kind, timeout):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(429, headers={"Retry-After": "1"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        if kind == "chat":
            provider = OpenAICompatibleClient(api_key="fake-key", http_client=http)
            with pytest.raises(LLMRequestError):
                provider.complete([{"role": "user", "content": "Hello"}], [])
        else:
            settings = Settings(vercel=True, embedding_api_key="fake-key", _env_file=None)
            provider = GeminiEmbedder(settings, client=http)
            with pytest.raises(EmbeddingError):
                provider.encode(["Hello"])
    assert len(requests) == 1
    assert requests[0].extensions["timeout"]["read"] == timeout


def test_hosted_preparation_seeds_once_and_preserves_mutations_and_index(engine):
    embedder = FakeEmbedder()
    assert prepare_vercel.prepare_database(engine, embedder=embedder) == 16
    with Session(engine) as session, session.begin():
        order = session.get(Order, 1003)
        original_time = order.placed_at
        order.status = OrderStatus.CANCELLED
        session.add(
            Message(customer_id=1, conversation_id="preserved", role="user", content="Keep me")
        )
    assert prepare_vercel.prepare_database(engine, embedder=embedder) == 16
    assert embedder.calls == 1
    with Session(engine) as session:
        assert prepare_vercel.check_database(session) == 16
        assert session.get(Order, 1003).status == OrderStatus.CANCELLED
        assert session.get(Order, 1003).placed_at == original_time
        assert session.scalar(select(func.count()).select_from(Message)) == 1
        assert session.scalar(select(func.count()).select_from(Order)) == 6


def test_failed_preparation_rolls_back_seed_and_can_be_retried(engine):
    class Unavailable:
        def encode(self, *_a, **_kw):
            raise EmbeddingError("Simulated outage")

    with pytest.raises(EmbeddingError):
        prepare_vercel.prepare_database(engine, embedder=Unavailable())
    with Session(engine) as session:
        for model in (Customer, Order, Refund, Ticket, DocChunk):
            assert session.scalar(select(func.count()).select_from(model)) == 0
    assert prepare_vercel.prepare_database(engine, embedder=FakeEmbedder()) == 16


def test_readiness_check_is_read_only_and_rejects_stale_policy_index(engine):
    with Session(engine) as session:
        with pytest.raises(ValueError, match="customer/orders"):
            prepare_vercel.check_database(session)
    prepare_vercel.prepare_database(engine, embedder=FakeEmbedder())
    with Session(engine) as session, session.begin():
        session.execute(
            delete(DocChunk).where(DocChunk.id == select(DocChunk.id).limit(1).scalar_subquery())
        )
    with Session(engine) as session:
        with pytest.raises(ValueError, match="stale"):
            prepare_vercel.check_database(session)
        assert not session.new and not session.dirty and not session.deleted


def test_hosted_preparation_check_never_connects_with_incomplete_settings(monkeypatch, capsys):
    monkeypatch.setattr(
        prepare_vercel, "get_engine", lambda: pytest.fail("Connected before validation")
    )
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:do-not-echo@db.example/demo")
    assert prepare_vercel.main(["--check"]) == 1
    output = capsys.readouterr()
    assert "Hosted settings are incomplete" in output.err
    assert "do-not-echo" not in output.err


def test_partial_demo_is_rejected_without_overwrite_or_provider_calls(engine):
    with Session(engine) as session, session.begin():
        session.add(Customer(id=2, name="Keep existing customer"))
    embedder = FakeEmbedder()
    with pytest.raises(prepare_vercel.PreparationError, match="separate empty demo database"):
        prepare_vercel.prepare_database(engine, embedder=embedder)
    assert embedder.calls == 0
    with Session(engine) as session:
        assert session.get(Customer, 2).name == "Keep existing customer"
        assert session.scalar(select(func.count()).select_from(Customer)) == 1
        assert session.scalar(select(func.count()).select_from(DocChunk)) == 0


@pytest.mark.parametrize("damage", ["missing_order", "wrong_owner", "missing_items"])
def test_readiness_requires_documented_demo_orders_and_ownership(engine, damage):
    prepare_vercel.prepare_database(engine, embedder=FakeEmbedder())
    with Session(engine) as session, session.begin():
        order = session.get(Order, 1003)
        if damage == "missing_order":
            session.delete(order)
        elif damage == "wrong_owner":
            order.customer_id = 2
        else:
            order.items.clear()
    with Session(engine) as session:
        with pytest.raises(prepare_vercel.PreparationError, match="incomplete"):
            prepare_vercel.check_database(session)
        assert session.scalar(select(func.count()).select_from(Order)) == (
            5 if damage == "missing_order" else 6
        )


def test_readiness_rejects_and_preparation_repairs_zero_policy_vectors(engine):
    embedder = FakeEmbedder()
    prepare_vercel.prepare_database(engine, embedder=embedder)
    with Session(engine) as session, session.begin():
        row = session.scalars(select(DocChunk)).first()
        row.embedding = [0.0] * 384
    with Session(engine) as session:
        with pytest.raises(prepare_vercel.PreparationError, match="vectors are invalid"):
            prepare_vercel.check_database(session)
    assert prepare_vercel.prepare_database(engine, embedder=embedder) == 16
    assert embedder.calls == 2


def test_read_only_check_needs_oidc_settings_but_no_provider_keys(
    hosted, monkeypatch, engine, capsys
):
    prepare_vercel.prepare_database(engine, embedder=FakeEmbedder())
    monkeypatch.setenv("DATABASE_URL", "postgresql://demo:fake@db.example/demo?sslmode=require")
    monkeypatch.delenv("OIDC_CLIENT_SECRET")
    monkeypatch.delenv("OIDC_CLIENT_ID")
    get_settings.cache_clear()
    monkeypatch.setattr(prepare_vercel, "get_engine", lambda: engine)
    monkeypatch.setattr(
        prepare_vercel,
        "prepare_database",
        lambda *_a, **_kw: pytest.fail("Read-only check wrote data"),
    )
    assert prepare_vercel.main(["--check"]) == 1
    assert "Hosted settings are incomplete" in capsys.readouterr().err
    monkeypatch.setenv("OIDC_CLIENT_ID", CLIENT_ID)
    monkeypatch.setenv("OIDC_CLIENT_SECRET", CLIENT_SECRET)
    get_settings.cache_clear()
    assert prepare_vercel.main(["--check"]) == 0
    assert "16 current policy sections" in capsys.readouterr().out


def test_prepare_validation_requires_oidc_and_rejects_local_demo_mode(hosted, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://demo:fake@db.example/demo?sslmode=require")
    monkeypatch.setenv("LLM_API_KEY", "fake-llm")
    monkeypatch.setenv("EMBEDDING_API_KEY", "fake-embed")
    get_settings.cache_clear()
    prepare_vercel.validate_settings(get_settings(), check_only=False)

    monkeypatch.setenv("LOCAL_DEMO_MODE", "1")
    get_settings.cache_clear()
    with pytest.raises(ValueError, match="LOCAL_DEMO_MODE"):
        prepare_vercel.validate_settings(get_settings(), check_only=False)
    with pytest.raises(ValueError, match="LOCAL_DEMO_MODE"):
        prepare_vercel.validate_settings(get_settings(), check_only=True)

    monkeypatch.delenv("LOCAL_DEMO_MODE")
    monkeypatch.setenv("PUBLIC_BASE_URL", "http://demo.example")
    get_settings.cache_clear()
    with pytest.raises(ValueError, match="https"):
        prepare_vercel.validate_settings(get_settings(), check_only=False)


@pytest.mark.parametrize(
    "damage",
    ["old_revision", "auth_login_states", "ticket_messages", "notifications", "inbox_column"],
)
def test_readiness_rejects_incomplete_schema_without_writing(engine, damage):
    from alembic import command
    from alembic.config import Config

    from app.db import MIGRATIONS_DIR

    prepare_vercel.prepare_database(engine, embedder=FakeEmbedder())
    with engine.begin() as connection:
        if damage == "old_revision":
            cfg = Config()
            cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
            cfg.attributes["connection"] = connection
            command.downgrade(cfg, "0003_auth_sessions")
        else:
            # Deliberately leave the head stamp unchanged while removing a required object.
            schema = (connection.get_execution_options().get("schema_translate_map") or {}).get(
                None
            )
            prefix = f'"{schema}".' if schema else ""
            if damage == "inbox_column":
                connection.execute(
                    text(f"ALTER TABLE {prefix}tickets RENAME COLUMN assigned_at TO x")
                )
            else:
                connection.execute(text(f"DROP TABLE {prefix}{damage}"))
    with Session(engine) as session:
        with pytest.raises(prepare_vercel.PreparationError, match="schema is missing or outdated"):
            prepare_vercel.check_database(session)
        assert session.scalar(select(func.count()).select_from(Order)) == 6
        assert session.scalar(select(func.count()).select_from(DocChunk)) == 16
        assert not session.new and not session.dirty and not session.deleted
