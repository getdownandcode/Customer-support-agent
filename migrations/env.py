"""Alembic environment for QuickBite.

Schemas are defined explicitly inside each historical revision. Never import the
mutable application ``Base.metadata`` here or in a revision file.
"""

from alembic import context
from sqlalchemy import text

from app.db import create_app_engine

config = context.config

# Revisions own their schema snapshots; autogenerate is intentionally disabled.
target_metadata = None


def _run_with_connection(connection) -> None:
    mapping = connection.get_execution_options().get("schema_translate_map") or {}
    schema = mapping.get(None)
    if schema is None and connection.dialect.name == "postgresql":
        # When callers isolate via search_path instead of schema_translate_map,
        # keep alembic_version in current_schema() rather than falling through to public.
        schema = connection.execute(text("SELECT current_schema()")).scalar()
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
    engine = create_app_engine(force_null_pool=True)
    try:
        with engine.begin() as connection:
            _run_with_connection(connection)
    finally:
        engine.dispose()


run_migrations_online()
