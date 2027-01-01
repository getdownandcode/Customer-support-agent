"""Exercise the reviewed Query-editor SQL against a disposable local PostgreSQL schema."""

from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from psycopg.errors import RaiseException, UndefinedColumn
from sqlalchemy import inspect, text

from app.db import MIGRATIONS_DIR

SQL_DIR = Path(__file__).resolve().parents[1] / "docs" / "deployment"


def test_query_editor_migration_matches_alembic_and_refuses_replay(engine, session):
    if engine.dialect.name != "postgresql":
        pytest.skip("Query-editor migration is PostgreSQL-only")
    schema = engine.get_execution_options()["schema_translate_map"][None]
    session.close()

    def signature():
        inspector = inspect(engine)
        return {
            "columns": [
                (c["name"], str(c["type"]), c["nullable"], c["default"])
                for c in inspector.get_columns("request_events", schema=schema)
            ],
            "pk": inspector.get_pk_constraint("request_events", schema=schema),
            "fk": sorted(
                inspector.get_foreign_keys("request_events", schema=schema),
                key=lambda row: row["name"],
            ),
            "check": inspector.get_check_constraints("request_events", schema=schema),
            "indexes": inspector.get_indexes("request_events", schema=schema),
        }

    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    with engine.begin() as connection:
        cfg.attributes["connection"] = connection
        command.downgrade(cfg, "0005_request_events")
    expected = signature()
    with engine.begin() as connection:
        cfg.attributes["connection"] = connection
        command.downgrade(cfg, "0004_refund_proposals")
        before = connection.scalar(text(f'SELECT count(*) FROM "{schema}".orders'))
    # Isolate the public-targeted script in this fixture's existing disposable schema.
    sql = (SQL_DIR / "qb003-0004-to-0005.sql").read_text()
    sql = sql.replace("public.", f'"{schema}".').replace("'public'", f"'{schema}'")
    sql = sql.replace("TO public, pg_catalog", f'TO "{schema}", pg_catalog')
    raw = engine.raw_connection()
    driver = raw.driver_connection
    driver.autocommit = True
    try:
        with driver.cursor() as cursor:
            cursor.execute(f'SET search_path TO "{schema}", public')
            cursor.execute(sql)
            assert signature() == expected
            with pytest.raises(RaiseException, match="expected exactly revision"):
                cursor.execute(sql)
            cursor.execute("ROLLBACK")
            smoke = (SQL_DIR / "qb003-preview-smoke.sql").read_text()
            smoke = smoke.replace("public.", f'"{schema}".').replace("'public'", f"'{schema}'")
            cursor.execute(smoke)
            cursor.execute(f'SELECT count(*) FROM "{schema}".orders')
            assert cursor.fetchone()[0] == before
            cursor.execute(f'SELECT count(*) FROM "{schema}".request_events')
            assert cursor.fetchone()[0] == 0
    finally:
        try:
            driver.rollback()
            driver.autocommit = False
        finally:
            raw.close()


@pytest.mark.parametrize("failure", ["wrong_schema", "partial", "ddl_failure"])
def test_query_editor_migration_guards_leave_revision_and_data_unchanged(engine, session, failure):
    if engine.dialect.name != "postgresql":
        pytest.skip("Query-editor migration is PostgreSQL-only")
    schema = engine.get_execution_options()["schema_translate_map"][None]
    session.close()
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    with engine.begin() as connection:
        cfg.attributes["connection"] = connection
        command.downgrade(cfg, "0004_refund_proposals")
        before = connection.scalar(text(f'SELECT count(*) FROM "{schema}".orders'))
    sql = (SQL_DIR / "qb003-0004-to-0005.sql").read_text()
    sql = sql.replace("public.", f'"{schema}".').replace("'public'", f"'{schema}'")
    sql = sql.replace("TO public, pg_catalog", f'TO "{schema}", pg_catalog')
    raw = engine.raw_connection()
    driver = raw.driver_connection
    driver.autocommit = True
    try:
        with driver.cursor() as cursor:
            cursor.execute(f'SET search_path TO "{schema}", public')
            if failure == "wrong_schema":
                cursor.execute("SET search_path TO public")
            elif failure == "partial":
                cursor.execute(
                    f'CREATE INDEX ix_request_events_refund_id ON "{schema}".orders (customer_id)'
                )
            else:
                sql = sql.replace("(ticket_id);", "(nonexistent_column);")
            with pytest.raises(UndefinedColumn if failure == "ddl_failure" else RaiseException):
                cursor.execute(sql)
            cursor.execute("ROLLBACK")
            cursor.execute(f'SELECT version_num FROM "{schema}".alembic_version')
            assert cursor.fetchone()[0] == "0004_refund_proposals"
            cursor.execute("SELECT to_regclass(%s)", (f'"{schema}".request_events',))
            assert cursor.fetchone()[0] is None
            cursor.execute("SELECT to_regclass(%s)", (f'"{schema}".request_events_id_seq',))
            assert cursor.fetchone()[0] is None
            cursor.execute(f'SELECT count(*) FROM "{schema}".orders')
            assert cursor.fetchone()[0] == before
    finally:
        try:
            driver.rollback()
            driver.autocommit = False
        finally:
            raw.close()


@pytest.mark.parametrize("damage", ["suppressed_closure", "different_constraint"])
def test_preview_smoke_rejects_false_passes(engine, session, damage):
    if engine.dialect.name != "postgresql":
        pytest.skip("Query-editor migration is PostgreSQL-only")
    from psycopg.errors import CheckViolation

    schema = engine.get_execution_options()["schema_translate_map"][None]
    session.close()
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    with engine.begin() as connection:
        cfg.attributes["connection"] = connection
        command.downgrade(cfg, "0005_request_events")
    with engine.begin() as connection:
        if damage == "suppressed_closure":
            connection.exec_driver_sql(
                f'CREATE FUNCTION "{schema}".suppress_closure() RETURNS trigger '
                "LANGUAGE plpgsql AS $$ BEGIN RETURN NULL; END $$"
            )
            connection.exec_driver_sql(
                f'CREATE TRIGGER suppress_closure BEFORE UPDATE ON "{schema}".tickets '
                f'FOR EACH ROW EXECUTE FUNCTION "{schema}".suppress_closure()'
            )
        else:
            connection.exec_driver_sql(
                f'ALTER TABLE "{schema}".request_events DROP CONSTRAINT request_event_target_valid'
            )
            connection.exec_driver_sql(
                f'ALTER TABLE "{schema}".request_events ADD CONSTRAINT different_target_check '
                "CHECK (NOT (refund_id IS NOT NULL AND ticket_id IS NOT NULL))"
            )
    sql = (SQL_DIR / "qb003-preview-smoke.sql").read_text()
    sql = sql.replace("public.", f'"{schema}".').replace("'public'", f"'{schema}'")
    raw = engine.raw_connection()
    driver = raw.driver_connection
    driver.autocommit = True
    try:
        with driver.cursor() as cursor:
            cursor.execute(f'SET search_path TO "{schema}", public')
            error = RaiseException if damage == "suppressed_closure" else CheckViolation
            with pytest.raises(error) as caught:
                cursor.execute(sql)
            if damage == "different_constraint":
                assert caught.value.diag.constraint_name == "different_target_check"
            cursor.execute("ROLLBACK")
            cursor.execute(f'SELECT count(*) FROM "{schema}".request_events')
            assert cursor.fetchone()[0] == 0
    finally:
        try:
            driver.rollback()
            driver.autocommit = False
        finally:
            raw.close()
