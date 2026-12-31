from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_settings


@lru_cache
def get_engine() -> Engine:
    return create_engine(get_settings().database_url, pool_pre_ping=True)


@lru_cache
def get_session_factory() -> sessionmaker[Session]:
    return sessionmaker(bind=get_engine(), expire_on_commit=False)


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
