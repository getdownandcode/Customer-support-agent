from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache

from alembic import command
from alembic.config import Config
from sqlalchemy import Connection, Engine, create_engine, event
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from app.config import PROJECT_ROOT, get_settings

MIGRATIONS_DIR = PROJECT_ROOT / "migrations"


def create_app_engine(*, force_null_pool: bool = False) -> Engine:
    settings = get_settings()
    if settings.vercel:
        # The managed provider pools connections; warm functions retain no idle sockets.
        return create_engine(
            settings.hosted_database_url(),
            pool_pre_ping=True,
            poolclass=NullPool,
            connect_args={"connect_timeout": 5, "prepare_threshold": None},
        )
    options = {"poolclass": NullPool} if force_null_pool else {}
    sqlite = make_url(settings.database_url).get_backend_name() == "sqlite"
    if sqlite:
        # Python 3.12's legacy mode can commit SAVEPOINT writes before the outer
        # Session transaction. Use real transactions for reads, DDL and savepoints.
        options["connect_args"] = {"autocommit": False}
    engine = create_engine(settings.database_url, pool_pre_ping=True, **options)
    if sqlite:

        @event.listens_for(engine, "connect")
        def enable_foreign_keys(connection, _record):
            # SQLite applies this PRAGMA only outside a transaction.
            autocommit = connection.autocommit
            connection.autocommit = True
            try:
                connection.execute("PRAGMA foreign_keys=ON")
            finally:
                connection.autocommit = autocommit

    return engine


@lru_cache
def get_engine() -> Engine:
    return create_app_engine()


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


def _migration_config() -> Config:
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    return config


def upgrade_database(target: Engine | Connection | None = None) -> None:
    """Apply versioned migrations to an engine or an injected connection.

    An Engine is upgraded inside one transaction; an injected connection belongs
    to its caller, which may scope it to an isolated schema or transaction.
    """
    config = _migration_config()
    if isinstance(target, Connection):
        config.attributes["connection"] = target
        command.upgrade(config, "head")
        return
    database_engine = target if target is not None else get_engine()
    with database_engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "head")


def init_db(engine: Engine | None = None) -> None:
    """Explicit setup/migration entrypoint for local and hosted preparation."""
    upgrade_database(engine)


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
