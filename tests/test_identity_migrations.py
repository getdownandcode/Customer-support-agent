import os
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, func, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import db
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
    TicketStatus,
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
from scripts.seed import seed_data

PG_ONLY = "Requires QUICKBITE_TEST_DATABASE_URL pointing at PostgreSQL"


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
    env_source = (MIGRATIONS_DIR / "env.py").read_text()
    assert "target_metadata = None" in env_source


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
        } <= tables
        with admin.connect() as connection:
            version = connection.execute(
                text(f'SELECT version_num FROM "{schema}".alembic_version')
            ).scalar_one()
            extension = connection.execute(
                text("SELECT extname FROM pg_extension WHERE extname = 'vector'")
            ).scalar_one()
        assert version == "0002_identity_sequence"
        assert extension == "vector"


def test_postgres_legacy_seeded_schema_adopts_and_preserves_data():
    with _raw_pg_schema() as (target, schema, admin):
        upgrade_database(target)
        now = datetime.now(UTC)
        with Session(target, expire_on_commit=False) as session:
            seed_data(session, now=now)
            order = session.get(Order, 1003)
            order.status = OrderStatus.CANCELLED
            session.add_all(
                [
                    Message(
                        customer_id=1,
                        conversation_id="legacy-chat",
                        role="user",
                        content="Keep this message",
                        meta_json={"preserved": True},
                        created_at=now,
                    ),
                    Refund(
                        order_id=1002,
                        amount=50,
                        reason="cold",
                        status=RefundStatus.PENDING,
                        created_at=now,
                    ),
                    Ticket(
                        customer_id=2,
                        order_id=2001,
                        summary="Keep this ticket",
                        status=TicketStatus.OPEN,
                        created_at=now,
                    ),
                    DocChunk(
                        source="refunds.md",
                        section="Legacy section",
                        content="Keep this vector",
                        embedding_model="gemini-embedding-001",
                        embedding=[1.0] + [0.0] * 383,
                    ),
                ]
            )
            session.commit()

        # Simulate the pre-Alembic database at the old seed IDs, including the
        # stale sequence that would otherwise allocate customer ID 1 again.
        with admin.begin() as connection:
            connection.execute(text(f'DROP TABLE "{schema}".identities'))
            connection.execute(text(f'DROP TABLE "{schema}".alembic_version'))
            sequence = connection.execute(
                text("SELECT pg_get_serial_sequence(:table_name, 'id')"),
                {"table_name": f'"{schema}".customers'},
            ).scalar_one()
            connection.execute(
                text("SELECT setval(CAST(:sequence AS regclass), 1, false)"),
                {"sequence": sequence},
            )
        assert "identities" not in inspect(admin).get_table_names(schema=schema)
        assert "alembic_version" not in inspect(admin).get_table_names(schema=schema)

        upgrade_database(target)
        upgrade_database(target)
        with admin.connect() as connection:
            version = connection.execute(
                text(f'SELECT version_num FROM "{schema}".alembic_version')
            ).scalar_one()
        assert version == "0002_identity_sequence"
        with Session(target) as session:
            assert [c.name for c in session.scalars(select(Customer).order_by(Customer.id))] == [
                "Aarav",
                "Meera",
            ]
            assert session.scalar(select(func.count()).select_from(Order)) == 6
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


def test_postgres_damaged_legacy_schema_is_refused_without_stamping():
    with _raw_pg_schema() as (target, schema, admin):
        upgrade_database(target)
        with admin.begin() as connection:
            connection.execute(text(f'DROP TABLE "{schema}".identities'))
            connection.execute(text(f'DROP TABLE "{schema}".alembic_version'))
            connection.execute(text(f'ALTER TABLE "{schema}".orders DROP COLUMN delivered_at'))
        with pytest.raises(RuntimeError, match="incompatible"):
            upgrade_database(target)
        tables = set(inspect(admin).get_table_names(schema=schema))
        assert "alembic_version" not in tables
        assert "identities" not in tables
        assert "orders" in tables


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
