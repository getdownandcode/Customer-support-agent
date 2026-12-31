import os
from collections.abc import Iterator
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.config import Settings, get_settings
from app.models import Base
from scripts.seed import seed_data


@pytest.fixture(autouse=True)
def isolated_settings(monkeypatch):
    # A developer's .env or exported live keys must never turn a unit test live.
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    for name in ("LLM_API_KEY", "EMBEDDING_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def reference_time() -> datetime:
    return datetime.now(UTC)


@pytest.fixture
def engine() -> Iterator[Engine]:
    database_url = os.environ.get("QUICKBITE_TEST_DATABASE_URL")
    if database_url:
        admin = create_engine(database_url)
        if admin.dialect.name != "postgresql":
            raise ValueError("QUICKBITE_TEST_DATABASE_URL must be PostgreSQL")
        schema = f"test_{uuid4().hex}"
        with admin.begin() as connection:
            connection.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
            connection.execute(text(f'CREATE SCHEMA "{schema}"'))
        target = admin.execution_options(schema_translate_map={None: schema})
        try:
            Base.metadata.create_all(target)
            yield target
        finally:
            with admin.begin() as connection:
                connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            admin.dispose()
        return

    target = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False, "autocommit": False},
        poolclass=StaticPool,
    )

    @event.listens_for(target, "connect")
    def enable_foreign_keys(connection, _record):
        # SQLite only applies this PRAGMA outside a transaction.
        autocommit = connection.autocommit
        connection.autocommit = True
        connection.execute("PRAGMA foreign_keys=ON")
        connection.autocommit = autocommit

    Base.metadata.create_all(target)
    yield target
    target.dispose()


@pytest.fixture
def session(engine: Engine, reference_time: datetime) -> Iterator[Session]:
    with Session(engine, expire_on_commit=False) as target:
        seed_data(target, now=reference_time)
        target.commit()
        yield target
        target.rollback()
