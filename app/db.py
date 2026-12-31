from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache

from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from app.config import get_settings


@lru_cache
def get_engine() -> Engine:
    settings = get_settings()
    if settings.vercel:
        if "database_url" not in settings.model_fields_set or not settings.database_url.startswith(
            "postgresql+psycopg://"
        ):
            raise ValueError("Vercel requires an explicit PostgreSQL DATABASE_URL")
        # The managed provider pools connections; warm functions retain no idle sockets.
        return create_engine(
            settings.database_url,
            pool_pre_ping=True,
            poolclass=NullPool,
            connect_args={"connect_timeout": 5, "prepare_threshold": None},
        )
    return create_engine(settings.database_url, pool_pre_ping=True)


@lru_cache
def get_session_factory() -> sessionmaker[Session]:
    factory = sessionmaker(bind=get_engine(), expire_on_commit=False)
    if get_settings().vercel:

        @event.listens_for(factory, "after_begin")
        def limit_database_waits(_session, _transaction, connection):
            # SET LOCAL also works with transaction-pooling database endpoints.
            connection.exec_driver_sql("SET LOCAL statement_timeout = '15s'")
            connection.exec_driver_sql("SET LOCAL lock_timeout = '5s'")

    return factory


def init_db(engine: Engine | None = None) -> None:
    from app.models import Base

    target = engine if engine is not None else get_engine()
    if target.dialect.name == "postgresql":
        with target.begin() as connection:
            connection.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
    Base.metadata.create_all(target)


@contextmanager
def session_scope(session: Session | None = None) -> Iterator[Session]:
    """Own and commit a new session; injected sessions belong to their caller."""
    if session is not None:
        yield session
        return
    with get_session_factory().begin() as owned:
        yield owned


def get_session() -> Iterator[Session]:
    with get_session_factory().begin() as session:
        yield session
