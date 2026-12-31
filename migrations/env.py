"""Alembic environment for QuickBite.

Schemas are defined explicitly inside each historical revision. Never import the
mutable application ``Base.metadata`` here or in a revision file.
"""

from alembic import context
from sqlalchemy import create_engine, pool

from app.config import get_settings

config = context.config

# Revisions own their schema snapshots; autogenerate is intentionally disabled.
target_metadata = None


def _run_with_connection(connection) -> None:
    mapping = connection.get_execution_options().get("schema_translate_map") or {}
    schema = mapping.get(None)
    options = {"connection": connection, "target_metadata": target_metadata}
    if schema is not None:
        # Alembic's version-table lookup uses table inspection rather than
        # schema_translate_map, so name the isolated schema explicitly.
        options["version_table_schema"] = schema
    context.configure(**options)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    injected = config.attributes.get("connection")
    if injected is not None:
        # Callers may pass a connection on an isolated schema; they own its transaction.
        _run_with_connection(injected)
        return
    engine = create_engine(get_settings().database_url, poolclass=pool.NullPool)
    try:
        with engine.connect() as connection:
            _run_with_connection(connection)
    finally:
        engine.dispose()


run_migrations_online()
