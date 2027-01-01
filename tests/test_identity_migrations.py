import importlib.util
import json
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from urllib.parse import quote_plus
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, delete, func, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app import db
from app.config import PROJECT_ROOT, get_settings
from app.db import MIGRATIONS_DIR, upgrade_database
from app.models import (
    Customer,
    DocChunk,
    Identity,
    IdentityRole,
    Message,
    Order,
    OrderStatus,
    Refund,
    RefundStatus,
    Ticket,
)
from app.services.identity import (
    CustomerNotFoundError,
    IdentityNotFoundError,
    IdentityRemappingError,
    IdentityValidationError,
    provision_identity,
    resolve_identity,
    set_staff_access,
)
from scripts import provision_identity as provision_cli
from scripts.seed import _sync_customer_sequence as seed_sync_customer_sequence
from scripts.seed import seed_data

PG_ONLY = "Requires QUICKBITE_TEST_DATABASE_URL pointing at PostgreSQL"

# Frozen PostgreSQL DDL snapshot emitted by 674bb52:app/models.py.
# Kept inline so tests stay independent of current models, migrations, and git history.
_FROZEN_LEGACY_674BB52_DDL = (
    """
    CREATE TABLE customers (
        id SERIAL NOT NULL,
        name VARCHAR(120) NOT NULL,
        PRIMARY KEY (id)
    )
    """,
    """
    CREATE TABLE doc_chunks (
        id SERIAL NOT NULL,
        source VARCHAR(255) NOT NULL,
        section VARCHAR(255) NOT NULL,
        content TEXT NOT NULL,
        embedding_model VARCHAR(160) NOT NULL,
        embedding VECTOR(384) NOT NULL,
        PRIMARY KEY (id),
        CONSTRAINT unique_policy_section UNIQUE (source, section)
    )
    """,
    """
    CREATE TABLE messages (
        id SERIAL NOT NULL,
        conversation_id VARCHAR(64) NOT NULL,
        customer_id INTEGER NOT NULL,
        role VARCHAR(16) NOT NULL,
        content TEXT NOT NULL,
        meta_json JSON NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        PRIMARY KEY (id),
        FOREIGN KEY(customer_id) REFERENCES customers (id)
    )
    """,
    "CREATE INDEX ix_messages_customer_id ON messages (customer_id)",
    "CREATE INDEX ix_messages_conversation_id ON messages (conversation_id)",
    """
    CREATE TABLE orders (
        id SERIAL NOT NULL,
        customer_id INTEGER NOT NULL,
        restaurant VARCHAR(160) NOT NULL,
        status VARCHAR(10) NOT NULL,
        delivery_fee INTEGER NOT NULL,
        total INTEGER NOT NULL,
        placed_at TIMESTAMP WITH TIME ZONE NOT NULL,
        eta TIMESTAMP WITH TIME ZONE NOT NULL,
        delivered_at TIMESTAMP WITH TIME ZONE,
        PRIMARY KEY (id),
        CONSTRAINT order_delivery_fee_nonnegative CHECK (delivery_fee >= 0),
        CONSTRAINT order_total_nonnegative CHECK (total >= 0),
        FOREIGN KEY(customer_id) REFERENCES customers (id),
        CONSTRAINT orderstatus CHECK (
            status IN ('placed', 'preparing', 'on_the_way', 'delivered', 'cancelled')
        )
    )
    """,
    "CREATE INDEX ix_orders_customer_id ON orders (customer_id)",
    """
    CREATE TABLE order_items (
        id SERIAL NOT NULL,
        order_id INTEGER NOT NULL,
        name VARCHAR(160) NOT NULL,
        price INTEGER NOT NULL,
        qty INTEGER NOT NULL,
        PRIMARY KEY (id),
        CONSTRAINT item_price_nonnegative CHECK (price >= 0),
        CONSTRAINT item_qty_positive CHECK (qty > 0),
        FOREIGN KEY(order_id) REFERENCES orders (id)
    )
    """,
    "CREATE INDEX ix_order_items_order_id ON order_items (order_id)",
    """
    CREATE TABLE refunds (
        id SERIAL NOT NULL,
        order_id INTEGER NOT NULL,
        amount INTEGER NOT NULL,
        reason VARCHAR(40) NOT NULL,
        status VARCHAR(8) NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        PRIMARY KEY (id),
        CONSTRAINT one_refund_per_order UNIQUE (order_id),
        CONSTRAINT refund_amount_nonnegative CHECK (amount >= 0),
        FOREIGN KEY(order_id) REFERENCES orders (id),
        CONSTRAINT refundstatus CHECK (status IN ('approved', 'pending', 'rejected'))
    )
    """,
    "CREATE INDEX ix_refunds_order_id ON refunds (order_id)",
    """
    CREATE TABLE tickets (
        id SERIAL NOT NULL,
        customer_id INTEGER NOT NULL,
        order_id INTEGER,
        summary TEXT NOT NULL,
        status VARCHAR(6) NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        PRIMARY KEY (id),
        FOREIGN KEY(customer_id) REFERENCES customers (id),
        FOREIGN KEY(order_id) REFERENCES orders (id),
        CONSTRAINT ticketstatus CHECK (status IN ('open', 'closed'))
    )
    """,
    "CREATE INDEX ix_tickets_order_id ON tickets (order_id)",
    "CREATE INDEX ix_tickets_customer_id ON tickets (customer_id)",
)


def _load_migration(filename: str):
    path = MIGRATIONS_DIR / "versions" / filename
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _create_frozen_legacy_schema(connection, schema: str) -> None:
    connection.execute(text(f'SET LOCAL search_path TO "{schema}", public'))
    for statement in _FROZEN_LEGACY_674BB52_DDL:
        connection.execute(text(statement))


def _seed_frozen_legacy_rows(connection, schema: str, now: datetime) -> None:
    connection.execute(text(f'SET LOCAL search_path TO "{schema}", public'))
    connection.execute(
        text("INSERT INTO customers (id, name) VALUES (1, 'Aarav'), (2, 'Meera')"),
    )
    connection.execute(
        text(
            "INSERT INTO orders "
            "(id, customer_id, restaurant, status, delivery_fee, total, "
            "placed_at, eta, delivered_at) "
            "VALUES "
            "(1001, 1, 'QuickBite Kitchen', 'on_the_way', 40, 380, :t, :t, NULL), "
            "(1002, 1, 'QuickBite Kitchen', 'delivered', 40, 300, :t, :t, :t), "
            "(1003, 1, 'QuickBite Kitchen', 'cancelled', 40, 250, :t, :t, NULL), "
            "(2001, 2, 'QuickBite Kitchen', 'delivered', 40, 390, :t, :t, :t)"
        ),
        {"t": now},
    )
    connection.execute(
        text(
            "INSERT INTO order_items (id, order_id, name, price, qty) VALUES "
            "(10011, 1001, 'Veg biryani', 280, 1), "
            "(10021, 1002, 'Paneer wrap', 260, 1), "
            "(10031, 1003, 'Masala dosa', 210, 1), "
            "(20011, 2001, 'Meera meal', 350, 1)"
        )
    )
    connection.execute(
        text(
            "INSERT INTO messages "
            "(conversation_id, customer_id, role, content, meta_json, created_at) "
            "VALUES ('legacy-chat', 1, 'user', 'Keep this message', CAST(:meta AS JSON), :t)"
        ),
        {"meta": json.dumps({"preserved": True}), "t": now},
    )
    connection.execute(
        text(
            "INSERT INTO refunds (order_id, amount, reason, status, created_at) "
            "VALUES (1002, 50, 'cold', 'pending', :t)"
        ),
        {"t": now},
    )
    connection.execute(
        text(
            "INSERT INTO tickets (customer_id, order_id, summary, status, created_at) "
            "VALUES (2, 2001, 'Keep this ticket', 'open', :t)"
        ),
        {"t": now},
    )
    vector = "[" + ",".join(["1.0"] + ["0.0"] * 383) + "]"
    connection.execute(
        text(
            "INSERT INTO doc_chunks (source, section, content, embedding_model, embedding) "
            "VALUES ('refunds.md', 'Legacy section', 'Keep this vector', "
            "'gemini-embedding-001', CAST(:vec AS vector))"
        ),
        {"vec": vector},
    )
    # Leave the serial sequence behind MAX(id) like the pre-Alembic explicit-ID seed.
    sequence = connection.execute(
        text("SELECT pg_get_serial_sequence(:table_name, 'id')"),
        {"table_name": f'"{schema}".customers'},
    ).scalar_one()
    connection.execute(
        text("SELECT setval(CAST(:sequence AS regclass), 1, false)"),
        {"sequence": sequence},
    )


def _with_search_path(url: str, schema: str) -> str:
    separator = "&" if "?" in url else "?"
    option = quote_plus(f"-csearch_path={schema},public")
    return f"{url}{separator}options={option}"


def _require_postgres(engine) -> None:
    if engine.dialect.name != "postgresql":
        pytest.skip(PG_ONLY)


def _table_ref(connection, name: str) -> str:
    mapping = connection.get_execution_options().get("schema_translate_map") or {}
    schema = mapping.get(None)
    quote = connection.dialect.identifier_preparer.quote
    if schema is None:
        return quote(name)
    return f"{quote(schema)}.{quote(name)}"


@contextmanager
def _raw_pg_schema():
    database_url = os.environ.get("QUICKBITE_TEST_DATABASE_URL")
    if not database_url:
        pytest.skip(PG_ONLY)
    admin = create_engine(database_url)
    if admin.dialect.name != "postgresql":
        admin.dispose()
        pytest.fail("QUICKBITE_TEST_DATABASE_URL must be PostgreSQL")
    schema = f"migration_{uuid4().hex}"
    with admin.begin() as connection:
        connection.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    target = admin.execution_options(schema_translate_map={None: schema})
    try:
        yield target, schema, admin
    finally:
        target.dispose()
        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def test_migrations_use_frozen_schemas_not_current_models():
    versions_dir = MIGRATIONS_DIR / "versions"
    version_files = sorted(versions_dir.glob("*.py"))
    assert len(version_files) >= 2
    for path in version_files:
        source = path.read_text()
        assert "app.models" not in source
        assert "Base.metadata" not in source
        assert "scripts.seed" not in source
    migration_0002 = (versions_dir / "0002_identity_sequence.py").read_text()
    assert "from app." not in migration_0002
    assert "import app" not in migration_0002
    env_source = (MIGRATIONS_DIR / "env.py").read_text()
    assert "target_metadata = None" in env_source
    assert "create_app_engine" in env_source


def test_check_expression_canonicalization_is_narrow():
    migration = _load_migration("0001_initial_schema.py")
    nonneg = ("cmp", "delivery_fee", ">=", "0")
    assert migration._check_expression_matches("delivery_fee >= 0", nonneg)
    assert migration._check_expression_matches("(delivery_fee >= 0)", nonneg)
    assert migration._check_expression_matches("((delivery_fee>=0))", nonneg)
    for bad in [
        "delivery_fee >= -999",
        "delivery_fee > 0",
        "delivery_fee >= 01",
        "NOT (delivery_fee >= 0)",
        "(delivery_fee >= 0) OR (delivery_fee < 0)",
        "(delivery_fee >= 0) AND (total >= 0)",
        None,
    ]:
        assert not migration._check_expression_matches(bad, nonneg), bad

    status_spec = (
        "enum",
        "status",
        ("placed", "preparing", "on_the_way", "delivered", "cancelled"),
    )
    assert migration._check_expression_matches(
        "status IN ('placed', 'preparing', 'on_the_way', 'delivered', 'cancelled')",
        status_spec,
    )
    assert migration._check_expression_matches(
        "status::text = ANY (ARRAY['placed'::character varying, 'preparing'::character varying, "
        "'on_the_way'::character varying, 'delivered'::character varying, "
        "'cancelled'::character varying]::text[])",
        status_spec,
    )
    assert migration._check_expression_matches(
        "((status)::text = ANY ((ARRAY['cancelled'::character varying, "
        "'delivered'::character varying, 'on_the_way'::character varying, "
        "'preparing'::character varying, 'placed'::character varying])::text[]))",
        status_spec,
    )
    for bad in [
        "status IN ('bogus')",
        "status IN ('placed', 'preparing', 'on_the_way', 'delivered')",
        "status IN ('placed', 'preparing', 'on_the_way', 'delivered', 'cancelled', 'bogus')",
        "status IN ('placed', 'placed', 'preparing', 'on_the_way', 'delivered')",
        "status IN ('placed', 'preparing', 'on_the_way', 'delivered', 'cancelled') OR true",
        "status::text = ANY (ARRAY['bogus'::character varying]::text[])",
    ]:
        assert not migration._check_expression_matches(bad, status_spec), bad


def test_alembic_env_reuses_hosted_engine_policy(monkeypatch, tmp_path):
    captured = {}

    def create(url, **kwargs):
        captured.update(url=url, **kwargs)
        return SimpleNamespace()

    monkeypatch.setenv("VERCEL", "1")
    monkeypatch.setenv("DATABASE_URL", "postgresql://demo:fake@db.example/demo?sslmode=require")
    get_settings.cache_clear()
    monkeypatch.setattr(db, "create_engine", create)
    db.create_app_engine(force_null_pool=True)
    assert captured["url"] == "postgresql+psycopg://demo:fake@db.example/demo?sslmode=require"
    assert captured["poolclass"] is NullPool
    assert captured["connect_args"] == {"connect_timeout": 5, "prepare_threshold": None}

    # Injected connections still work without touching hosted TLS env settings.
    monkeypatch.setenv("DATABASE_URL", "postgresql://demo:fake@db.example/demo?sslmode=disable")
    get_settings.cache_clear()
    sqlite_engine = create_engine(f"sqlite:///{tmp_path / 'injected.db'}")
    try:
        with sqlite_engine.begin() as connection:
            upgrade_database(connection)
        assert "identities" in inspect(sqlite_engine).get_table_names()
    finally:
        sqlite_engine.dispose()


@pytest.mark.parametrize(
    "query",
    ["", "?sslmode=disable", "?sslmode=prefer", "?sslmode=require&sslmode=disable"],
)
def test_alembic_cli_enforces_hosted_tls_before_connecting(query):
    env = os.environ.copy()
    env["VERCEL"] = "1"
    env["DATABASE_URL"] = f"postgresql://demo:do-not-connect@db.invalid/demo{query}"
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode != 0
    assert "sslmode" in result.stderr
    assert "do-not-connect" not in result.stderr


def test_alembic_cli_upgrades_isolated_postgres_schema_via_search_path():
    database_url = os.environ.get("QUICKBITE_TEST_DATABASE_URL")
    if not database_url:
        pytest.skip(PG_ONLY)
    with _raw_pg_schema() as (_target, schema, admin):
        with admin.connect() as connection:
            public_has_version = (
                connection.execute(
                    text("SELECT to_regclass('public.alembic_version')")
                ).scalar_one()
                is not None
            )
            public_version_before = (
                connection.execute(text("SELECT version_num FROM public.alembic_version")).scalar()
                if public_has_version
                else None
            )
        env = os.environ.copy()
        env["VERCEL"] = "0"
        env["DATABASE_URL"] = _with_search_path(database_url, schema)
        result = subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=PROJECT_ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.returncode == 0, result.stderr
        tables = set(inspect(admin).get_table_names(schema=schema))
        assert {
            "alembic_version",
            "customers",
            "orders",
            "identities",
            "auth_sessions",
            "auth_login_states",
            "refund_proposals",
            "doc_chunks",
        } <= tables
        with admin.connect() as connection:
            version = connection.execute(
                text(f'SELECT version_num FROM "{schema}".alembic_version')
            ).scalar_one()
            public_has_version_after = (
                connection.execute(
                    text("SELECT to_regclass('public.alembic_version')")
                ).scalar_one()
                is not None
            )
            public_version_after = (
                connection.execute(text("SELECT version_num FROM public.alembic_version")).scalar()
                if public_has_version_after
                else None
            )
        assert version == "0004_refund_proposals"
        assert public_has_version_after == public_has_version
        assert public_version_after == public_version_before


def test_resolve_identity_creates_distinct_customer_and_reuses_mapping(session: Session):
    first = resolve_identity(
        "https://id.example.test",
        "subject-a",
        display_name="  Asha  ",
        session=session,
    )
    assert first.role == IdentityRole.CUSTOMER
    assert first.customer_id not in {1, 2}
    assert session.get(Customer, first.customer_id).name == "Asha"
    assert session.get(Customer, 1).name == "Aarav"

    repeated = resolve_identity(
        "https://id.example.test", "subject-a", display_name="Ignored", session=session
    )
    assert repeated.id == first.id
    assert repeated.customer_id == first.customer_id
    assert repeated.role == IdentityRole.CUSTOMER

    second = resolve_identity("https://id.example.test", "subject-b", session=session)
    assert second.customer_id != first.customer_id
    assert second.customer_id not in {1, 2}
    assert second.role == IdentityRole.CUSTOMER
    assert session.scalar(select(func.count()).select_from(Identity)) == 2
    assert session.scalar(select(func.count()).select_from(Customer)) == 4


def test_resolve_identity_validates_claims_without_writes(session: Session):
    for issuer, subject in [
        ("", "subject"),
        ("https://id.example.test", ""),
        (" https://id.example.test", "subject"),
        ("https://id.example.test", "subject "),
        ("x" * 256, "subject"),
        ("https://id.example.test", "x" * 256),
        ("bad\x00issuer", "subject"),
        ("https://id.example.test", "bad\x00subject"),
        (None, "subject"),
    ]:
        with pytest.raises(IdentityValidationError):
            resolve_identity(issuer, subject, session=session)
    assert session.scalar(select(func.count()).select_from(Identity)) == 0
    assert session.scalar(select(func.count()).select_from(Customer)) == 2


def test_display_name_rejects_nul_without_database_errors(session: Session):
    with pytest.raises(IdentityValidationError, match="display_name"):
        resolve_identity(
            "https://id.example.test", "subject", display_name="A\x00B", session=session
        )
    assert session.scalar(select(func.count()).select_from(Identity)) == 0
    assert session.scalar(select(func.count()).select_from(Customer)) == 2


def test_identity_unique_pair_and_server_default_customer_role(session: Session):
    connection = session.connection()
    table = _table_ref(connection, "identities")
    session.execute(
        text(
            f"INSERT INTO {table} (issuer, subject, customer_id) "
            "VALUES (:issuer, :subject, :customer_id)"
        ),
        {"issuer": "https://id.example.test", "subject": "sub-1", "customer_id": 1},
    )
    session.flush()
    inserted = session.scalar(
        select(Identity).where(
            Identity.issuer == "https://id.example.test", Identity.subject == "sub-1"
        )
    )
    assert inserted is not None
    assert inserted.role == IdentityRole.CUSTOMER
    assert inserted.created_at.tzinfo is not None
    with pytest.raises(IntegrityError):
        with session.begin_nested():
            session.add(
                Identity(
                    issuer="https://id.example.test",
                    subject="sub-1",
                    customer_id=2,
                    role=IdentityRole.STAFF,
                )
            )
            session.flush()
    session.add(
        Identity(
            issuer="https://other.example.test",
            subject="sub-1",
            customer_id=2,
            role=IdentityRole.CUSTOMER,
        )
    )
    session.flush()
    assert session.scalar(select(func.count()).select_from(Identity)) == 2


def test_provision_identity_links_demo_customer_and_refuses_remapping(session: Session):
    identity = provision_identity(
        "https://id.example.test",
        "owner",
        customer_id=1,
        session=session,
    )
    assert identity.customer_id == 1
    assert identity.role == IdentityRole.CUSTOMER

    repeated = provision_identity(
        "https://id.example.test", "owner", customer_id=1, session=session
    )
    assert repeated.id == identity.id
    assert repeated.role == IdentityRole.CUSTOMER

    granted = provision_identity(
        "https://id.example.test", "owner", customer_id=1, staff=True, session=session
    )
    assert granted.id == identity.id
    assert granted.role == IdentityRole.STAFF
    preserved = provision_identity(
        "https://id.example.test", "owner", customer_id=1, session=session
    )
    assert preserved.role == IdentityRole.STAFF
    revoked = provision_identity(
        "https://id.example.test", "owner", customer_id=1, staff=False, session=session
    )
    assert revoked.role == IdentityRole.CUSTOMER

    with pytest.raises(IdentityRemappingError, match="already linked"):
        provision_identity("https://id.example.test", "owner", customer_id=2, session=session)
    unchanged = session.scalar(select(Identity).where(Identity.subject == "owner"))
    assert unchanged.customer_id == 1
    assert unchanged.role == IdentityRole.CUSTOMER

    with pytest.raises(CustomerNotFoundError):
        provision_identity(
            "https://id.example.test", "missing-customer", customer_id=99, session=session
        )
    for bad_id in (0, -1, True):
        with pytest.raises(IdentityValidationError):
            provision_identity(
                "https://id.example.test", "bad-id", customer_id=bad_id, session=session
            )
    with pytest.raises(IdentityValidationError):
        provision_identity(
            "https://id.example.test", "bad-flag", customer_id=1, staff="yes", session=session
        )
    assert session.scalar(select(func.count()).select_from(Identity)) == 1


def test_set_staff_access_requires_provisioned_identity(session: Session):
    with pytest.raises(IdentityNotFoundError):
        set_staff_access("https://id.example.test", "nobody", staff=True, session=session)
    identity = provision_identity(
        "https://id.example.test", "agent", customer_id=2, session=session
    )
    assert identity.role == IdentityRole.CUSTOMER
    assert (
        set_staff_access("https://id.example.test", "agent", staff=True, session=session).role
        == IdentityRole.STAFF
    )
    assert (
        set_staff_access("https://id.example.test", "agent", staff=False, session=session).role
        == IdentityRole.CUSTOMER
    )
    with pytest.raises(IdentityValidationError):
        set_staff_access("https://id.example.test", "agent", staff=1, session=session)


def test_provisioning_cli_is_explicit_and_terminal_only(tmp_path, monkeypatch, capsys):
    database_url = f"sqlite:///{tmp_path / 'provision.db'}"
    monkeypatch.setenv("DATABASE_URL", database_url)
    db.get_engine.cache_clear()
    db.get_session_factory.cache_clear()
    try:
        db.init_db()
        with db.get_session_factory().begin() as session:
            session.add_all([Customer(id=1, name="Aarav"), Customer(id=2, name="Meera")])

        monkeypatch.setattr(
            db.command,
            "upgrade",
            lambda *_a, **_kw: pytest.fail("Provisioning must not run pending migrations"),
        )

        assert (
            provision_cli.main(
                [
                    "link",
                    "--issuer",
                    "https://id.example.test",
                    "--subject",
                    "staff-1",
                    "--customer-id",
                    "1",
                    "--staff",
                ]
            )
            == 0
        )
        with Session(db.get_engine()) as session:
            identity = session.scalar(select(Identity).where(Identity.subject == "staff-1"))
            assert identity.customer_id == 1
            assert identity.role == IdentityRole.STAFF

        assert (
            provision_cli.main(
                [
                    "revoke-staff",
                    "--issuer",
                    "https://id.example.test",
                    "--subject",
                    "staff-1",
                ]
            )
            == 0
        )
        assert (
            provision_cli.main(
                [
                    "grant-staff",
                    "--issuer",
                    "https://id.example.test",
                    "--subject",
                    "staff-1",
                ]
            )
            == 0
        )
        assert (
            provision_cli.main(
                [
                    "link",
                    "--issuer",
                    "https://id.example.test",
                    "--subject",
                    "staff-1",
                    "--customer-id",
                    "2",
                ]
            )
            == 1
        )
        assert "refusing to remap" in capsys.readouterr().err
        assert (
            provision_cli.main(
                [
                    "grant-staff",
                    "--issuer",
                    "https://id.example.test",
                    "--subject",
                    "unknown",
                ]
            )
            == 1
        )
        with Session(db.get_engine()) as session:
            identity = session.scalar(select(Identity).where(Identity.subject == "staff-1"))
            assert identity.customer_id == 1
            assert identity.role == IdentityRole.STAFF
            assert session.scalar(select(func.count()).select_from(Identity)) == 1
    finally:
        db.get_engine.cache_clear()
        db.get_session_factory.cache_clear()


def test_postgres_fresh_migration_via_injected_connection_is_idempotent():
    with _raw_pg_schema() as (target, schema, admin):
        with target.begin() as connection:
            upgrade_database(connection)
            upgrade_database(connection)
        upgrade_database(target)
        tables = set(inspect(admin).get_table_names(schema=schema))
        assert {
            "alembic_version",
            "customers",
            "orders",
            "order_items",
            "refunds",
            "tickets",
            "messages",
            "doc_chunks",
            "identities",
            "auth_sessions",
            "auth_login_states",
            "refund_proposals",
        } <= tables
        with admin.connect() as connection:
            version = connection.execute(
                text(f'SELECT version_num FROM "{schema}".alembic_version')
            ).scalar_one()
            extension = connection.execute(
                text("SELECT extname FROM pg_extension WHERE extname = 'vector'")
            ).scalar_one()
        assert version == "0004_refund_proposals"
        assert extension == "vector"


def test_postgres_legacy_seeded_schema_adopts_and_preserves_data():
    with _raw_pg_schema() as (target, schema, admin):
        now = datetime.now(UTC)
        # Build the legacy database from the frozen 674bb52 SQL DDL, not these migrations.
        with admin.begin() as connection:
            _create_frozen_legacy_schema(connection, schema)
            _seed_frozen_legacy_rows(connection, schema, now)
        assert "identities" not in inspect(admin).get_table_names(schema=schema)
        assert "alembic_version" not in inspect(admin).get_table_names(schema=schema)

        upgrade_database(target)
        upgrade_database(target)
        with admin.connect() as connection:
            version = connection.execute(
                text(f'SELECT version_num FROM "{schema}".alembic_version')
            ).scalar_one()
        assert version == "0004_refund_proposals"
        with Session(target) as session:
            assert [c.name for c in session.scalars(select(Customer).order_by(Customer.id))] == [
                "Aarav",
                "Meera",
            ]
            assert session.scalar(select(func.count()).select_from(Order)) == 4
            assert session.get(Order, 1003).status == OrderStatus.CANCELLED
            message = session.scalar(select(Message))
            assert message.content == "Keep this message"
            assert message.meta_json == {"preserved": True}
            refund = session.scalar(select(Refund))
            assert (refund.order_id, refund.amount, refund.reason) == (1002, 50, "cold")
            assert refund.status == RefundStatus.PENDING
            ticket = session.scalar(select(Ticket))
            assert ticket.summary == "Keep this ticket"
            chunk = session.scalar(select(DocChunk))
            assert chunk.content == "Keep this vector"
            assert chunk.embedding[0] == pytest.approx(1.0)
            assert session.scalar(select(func.count()).select_from(Identity)) == 0

            created = resolve_identity("https://id.example.test", "after-legacy", session=session)
            session.commit()
            assert created.customer_id == 3
            assert session.get(Customer, 3).name == "QuickBite customer"


def test_postgres_legacy_adoption_works_via_search_path_without_translate_map():
    with _raw_pg_schema() as (_target, schema, admin):
        with admin.begin() as connection:
            _create_frozen_legacy_schema(connection, schema)
            _seed_frozen_legacy_rows(connection, schema, datetime.now(UTC))
        with admin.begin() as connection:
            connection.execute(text(f'SET LOCAL search_path TO "{schema}", public'))
            upgrade_database(connection)
        with admin.connect() as connection:
            version = connection.execute(
                text(f'SELECT version_num FROM "{schema}".alembic_version')
            ).scalar_one()
        assert version == "0004_refund_proposals"
        assert "identities" in inspect(admin).get_table_names(schema=schema)


def test_postgres_partial_legacy_schema_is_refused_without_stamping():
    with _raw_pg_schema() as (target, schema, admin):
        with admin.begin() as connection:
            connection.execute(
                text(
                    f'CREATE TABLE "{schema}".customers '
                    "(id SERIAL PRIMARY KEY, name VARCHAR(120) NOT NULL)"
                )
            )
            connection.execute(
                text(f'INSERT INTO "{schema}".customers (id, name) VALUES (1, :name)'),
                {"name": "Legacy owner"},
            )
        with pytest.raises(RuntimeError, match="partial|incompatible"):
            upgrade_database(target)
        tables = set(inspect(admin).get_table_names(schema=schema))
        assert tables == {"customers"}
        with admin.connect() as connection:
            assert (
                connection.execute(
                    text(f'SELECT name FROM "{schema}".customers WHERE id = 1')
                ).scalar_one()
                == "Legacy owner"
            )


@pytest.mark.parametrize(
    "damage_sql",
    [
        "ALTER TABLE orders DROP COLUMN delivered_at",
        "ALTER TABLE orders DROP CONSTRAINT order_delivery_fee_nonnegative, "
        "ADD CONSTRAINT order_delivery_fee_nonnegative CHECK (delivery_fee >= -999)",
        "ALTER TABLE orders DROP CONSTRAINT orderstatus, "
        "ADD CONSTRAINT orderstatus CHECK (status IN ('bogus'))",
        "DROP INDEX ix_orders_customer_id; "
        "CREATE UNIQUE INDEX ix_orders_customer_id ON orders (total)",
        "ALTER TABLE orders ADD CONSTRAINT extra_total_check CHECK (total > 999999)",
        "CREATE UNIQUE INDEX uq_orders_restaurant ON orders (restaurant)",
        "CREATE UNIQUE INDEX uq_orders_delivered_restaurant "
        "ON orders (restaurant) WHERE delivered_at IS NOT NULL",
        "ALTER TABLE orders DROP CONSTRAINT order_delivery_fee_nonnegative, "
        "ADD CONSTRAINT order_delivery_fee_nonnegative CHECK (delivery_fee >= 0) NOT VALID",
        "ALTER TABLE orders DROP CONSTRAINT orders_customer_id_fkey, "
        "ADD CONSTRAINT orders_customer_id_fkey "
        "FOREIGN KEY (customer_id) REFERENCES customers (id) ON DELETE CASCADE",
    ],
    ids=[
        "missing_column",
        "relaxed_delivery_fee_check",
        "bogus_orderstatus_check",
        "unique_index_on_wrong_column",
        "extra_check_constraint",
        "extra_unique_index",
        "extra_partial_unique_index",
        "not_valid_check_constraint",
        "fk_on_delete_cascade",
    ],
)
def test_postgres_incompatible_legacy_schema_is_refused_without_stamping(damage_sql):
    with _raw_pg_schema() as (target, schema, admin):
        with admin.begin() as connection:
            _create_frozen_legacy_schema(connection, schema)
            for statement in damage_sql.split(";"):
                if statement.strip():
                    connection.execute(text(statement))
        with pytest.raises(RuntimeError, match="incompatible|unexpected|unvalidated"):
            upgrade_database(target)
        tables = set(inspect(admin).get_table_names(schema=schema))
        assert "alembic_version" not in tables
        assert "identities" not in tables
        assert "orders" in tables


def test_postgres_cross_schema_fk_is_refused_with_translate_map_and_search_path():
    with _raw_pg_schema() as (target, schema, admin):
        other_schema = f"other_{uuid4().hex}"
        with admin.begin() as connection:
            connection.execute(text(f'CREATE SCHEMA "{other_schema}"'))
            connection.execute(
                text(
                    f'CREATE TABLE "{other_schema}".customers '
                    "(id SERIAL PRIMARY KEY, name VARCHAR(120) NOT NULL)"
                )
            )
            _create_frozen_legacy_schema(connection, schema)
            connection.execute(
                text(f'ALTER TABLE "{schema}".orders DROP CONSTRAINT orders_customer_id_fkey')
            )
            connection.execute(
                text(
                    f'ALTER TABLE "{schema}".orders ADD CONSTRAINT orders_customer_id_fkey '
                    f'FOREIGN KEY (customer_id) REFERENCES "{other_schema}".customers (id)'
                )
            )
        try:
            with pytest.raises(RuntimeError, match="foreign keys"):
                upgrade_database(target)
            assert "alembic_version" not in inspect(admin).get_table_names(schema=schema)

            with pytest.raises(RuntimeError, match="foreign keys"):
                with admin.begin() as connection:
                    connection.execute(text(f'SET LOCAL search_path TO "{schema}", public'))
                    upgrade_database(connection)
            assert "alembic_version" not in inspect(admin).get_table_names(schema=schema)
        finally:
            with admin.begin() as connection:
                connection.execute(text(f'DROP SCHEMA "{other_schema}" CASCADE'))


def test_postgres_composite_fk_is_refused_without_stamping():
    with _raw_pg_schema() as (target, schema, admin):
        with admin.begin() as connection:
            _create_frozen_legacy_schema(connection, schema)
            connection.execute(
                text(
                    f'ALTER TABLE "{schema}".customers '
                    "ADD CONSTRAINT uq_customers_id_name UNIQUE (id, name)"
                )
            )
            connection.execute(
                text(f'ALTER TABLE "{schema}".orders DROP CONSTRAINT orders_customer_id_fkey')
            )
            connection.execute(
                text(
                    f'ALTER TABLE "{schema}".orders ADD CONSTRAINT orders_customer_id_fkey '
                    f'FOREIGN KEY (customer_id, restaurant) REFERENCES "{schema}".customers '
                    "(id, name)"
                )
            )
        with pytest.raises(RuntimeError, match="foreign keys|unique"):
            upgrade_database(target)
        assert "alembic_version" not in inspect(admin).get_table_names(schema=schema)


@pytest.mark.parametrize("helper", ["migration", "seed"])
def test_postgres_sequence_sync_advances_forward_only_and_handles_empty(helper):
    migration_0002 = _load_migration("0002_identity_sequence.py")
    with _raw_pg_schema() as (target, schema, admin):
        upgrade_database(target)

        def run_sync(session: Session) -> None:
            if helper == "migration":
                migration_0002._sync_customer_sequence(session.connection())
            else:
                seed_sync_customer_sequence(session)

        def sequence_name(conn) -> str:
            return conn.execute(
                text("SELECT pg_get_serial_sequence(:table_name, 'id')"),
                {"table_name": f'"{schema}".customers'},
            ).scalar_one()

        # Empty table with fresh uncalled sequence at 1 stays uncalled at 1.
        with Session(target) as session:
            seq = sequence_name(session.connection())
            run_sync(session)
            session.commit()
            assert (
                session.execute(
                    text("SELECT nextval(CAST(:sequence AS regclass))"),
                    {"sequence": seq},
                ).scalar_one()
                == 1
            )

        # Empty table with ahead called sequence stays at next ID 6.
        with Session(target) as session:
            seq = sequence_name(session.connection())
            session.execute(
                text("SELECT setval(CAST(:sequence AS regclass), 5, true)"),
                {"sequence": seq},
            )
            run_sync(session)
            session.commit()
            assert (
                session.execute(
                    text("SELECT nextval(CAST(:sequence AS regclass))"),
                    {"sequence": seq},
                ).scalar_one()
                == 6
            )

        # MAX(id)=2 with called sequence at 5 must keep next ID at 6, never rewind to 3.
        with Session(target) as session:
            session.add_all([Customer(id=1, name="Aarav"), Customer(id=2, name="Meera")])
            session.flush()
            seq = sequence_name(session.connection())
            session.execute(
                text("SELECT setval(CAST(:sequence AS regclass), 5, true)"),
                {"sequence": seq},
            )
            run_sync(session)
            session.commit()
            new_customer = Customer(name="Ahead")
            session.add(new_customer)
            session.commit()
            assert new_customer.id == 6

        # MAX(id)=2 with uncalled sequence at 2 would collide with ID 2; must advance to 3.
        with Session(target) as session:
            session.execute(delete(Customer).where(Customer.id > 2))
            seq = sequence_name(session.connection())
            session.execute(
                text("SELECT setval(CAST(:sequence AS regclass), 2, false)"),
                {"sequence": seq},
            )
            run_sync(session)
            session.commit()
            new_customer = Customer(name="No collide")
            session.add(new_customer)
            session.commit()
            assert new_customer.id == 3

        # MAX(id)=2 with uncalled sequence at 8 must remain 8.
        with Session(target) as session:
            session.execute(delete(Customer).where(Customer.id > 2))
            seq = sequence_name(session.connection())
            session.execute(
                text("SELECT setval(CAST(:sequence AS regclass), 8, false)"),
                {"sequence": seq},
            )
            run_sync(session)
            session.commit()
            new_customer = Customer(name="Uncalled ahead")
            session.add(new_customer)
            session.commit()
            assert new_customer.id == 8


@pytest.mark.parametrize("helper", ["migration", "seed"])
def test_postgres_sequence_sync_refuses_missing_owned_sequence(helper):
    migration_0002 = _load_migration("0002_identity_sequence.py")
    with _raw_pg_schema() as (target, schema, admin):
        with admin.begin() as connection:
            connection.execute(
                text(
                    f'CREATE TABLE "{schema}".customers '
                    "(id INTEGER PRIMARY KEY, name VARCHAR(120) NOT NULL)"
                )
            )
        with Session(target) as session:
            with pytest.raises(RuntimeError, match="no owned sequence"):
                if helper == "migration":
                    migration_0002._sync_customer_sequence(session.connection())
                else:
                    seed_sync_customer_sequence(session)


@pytest.mark.parametrize("helper", ["migration", "seed"])
def test_postgres_sequence_sync_blocks_concurrent_inserts(helper):
    migration_0002 = _load_migration("0002_identity_sequence.py")
    with _raw_pg_schema() as (target, schema, admin):
        upgrade_database(target)
        with Session(target) as session:
            session.add_all([Customer(id=1, name="Aarav"), Customer(id=2, name="Meera")])
            session.flush()
            seq = session.execute(
                text("SELECT pg_get_serial_sequence(:table_name, 'id')"),
                {"table_name": f'"{schema}".customers'},
            ).scalar_one()
            session.execute(
                text("SELECT setval(CAST(:sequence AS regclass), 1, false)"),
                {"sequence": seq},
            )
            session.commit()

        inserted = threading.Event()

        def concurrent_insert() -> int:
            with Session(target) as other:
                customer = Customer(name="Concurrent")
                other.add(customer)
                other.commit()
                inserted.set()
                return customer.id

        with Session(target) as sync_session:
            if helper == "migration":
                migration_0002._sync_customer_sequence(sync_session.connection())
            else:
                seed_sync_customer_sequence(sync_session)
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(concurrent_insert)
                assert not inserted.wait(timeout=0.3)
                sync_session.commit()
                assigned_id = future.result(timeout=10)
        assert assigned_id == 3


def test_postgres_seeded_sequence_allocates_next_customer_without_collision(engine):
    _require_postgres(engine)
    with Session(engine) as session:
        seed_data(session)
        session.commit()
    with Session(engine) as session:
        customer = Customer(name="New customer")
        session.add(customer)
        session.commit()
        assert customer.id == 3
    with Session(engine) as session:
        identity = resolve_identity("https://id.example.test", "seq-user", session=session)
        session.commit()
        assert identity.customer_id == 4


def test_postgres_concurrent_identity_resolution_allocates_unique_customers(engine):
    _require_postgres(engine)
    with Session(engine) as session:
        seed_data(session)
        session.commit()

    def resolve(subject: str) -> int:
        with Session(engine) as session:
            identity = resolve_identity("https://id.example.test", subject, session=session)
            session.commit()
            return identity.customer_id

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(resolve, [f"user-{index}" for index in range(4)]))
    assert len(set(results)) == 4
    assert not set(results) & {1, 2}
    with Session(engine) as session:
        assert session.scalar(select(func.count()).select_from(Identity)) == 4
        assert session.scalar(select(func.count()).select_from(Customer)) == 6


def test_postgres_duplicate_identity_race_leaves_no_orphan_customer(engine):
    _require_postgres(engine)
    with Session(engine) as session:
        seed_data(session)
        session.commit()

    issuer, subject = "https://id.example.test", "same-subject"
    with Session(engine, expire_on_commit=False) as first_session:
        first = resolve_identity(issuer, subject, session=first_session)
        first_id, first_customer_id = first.id, first.customer_id

        def concurrent_resolve() -> tuple[int, int]:
            with Session(engine) as second_session:
                second = resolve_identity(issuer, subject, session=second_session)
                second_id, second_customer_id = second.id, second.customer_id
                second_session.commit()
                return second_id, second_customer_id

        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(concurrent_resolve)
            # Let the second transaction attempt its insert while the first is open.
            time.sleep(0.4)
            first_session.commit()
            second_id, second_customer_id = future.result(timeout=10)
    assert second_id == first_id
    assert second_customer_id == first_customer_id
    with Session(engine) as session:
        assert session.scalar(select(func.count()).select_from(Identity)) == 1
        assert session.scalar(select(func.count()).select_from(Customer)) == 3
        assert (
            session.scalar(select(func.count()).select_from(Customer).where(Customer.id > 2)) == 1
        )
