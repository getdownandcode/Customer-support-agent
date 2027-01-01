"""Prepare the hosted demo explicitly; never run this during a build/cold start."""

import argparse
import sys
from collections.abc import Sequence

from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, inspect, select, text
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db import MIGRATIONS_DIR, get_engine, init_db
from app.models import Base, Customer, DocChunk, Order
from app.rag.ingest import (
    Embedder,
    EmbeddingValidationError,
    ingest_policies,
    load_policy_sections,
    normalize_vector,
)
from scripts.seed import seed_data


class PreparationError(ValueError):
    """An actionable, safe diagnostic without connection strings or input values."""


def validate_settings(settings: Settings, *, check_only: bool = False) -> None:
    if not settings.vercel:
        raise ValueError("Set VERCEL=1 for hosted preparation.")
    if settings.local_demo_misconfigured:
        raise ValueError("LOCAL_DEMO_MODE cannot be enabled on Vercel.")
    settings.hosted_database_url()
    oidc_error = settings.oidc_config_error()
    if oidc_error is not None:
        raise ValueError(oidc_error)
    if check_only:
        return
    for name in ("llm_api_key", "embedding_api_key"):
        if not getattr(settings, name).get_secret_value().strip():
            raise ValueError(f"Set {name.upper()}.")


def check_demo_rows(session: Session) -> None:
    required = {1001: 1, 1002: 1, 1003: 1, 1004: 1, 1005: 1, 2001: 2}
    orders = list(session.scalars(select(Order).where(Order.id.in_(required))))
    if (
        session.get(Customer, get_settings().demo_customer_id) is None
        or len(orders) != len(required)
        or any(order.customer_id != required[order.id] or not order.items for order in orders)
    ):
        raise PreparationError(
            "Demo customer/orders are incomplete. Preparation preserves existing data; "
            "it will not overwrite a partial database. Restore the missing demo rows or "
            "use a separate empty demo database. Reset only if existing operational data "
            "can be discarded."
        )


def check_schema(session: Session) -> None:
    """Verify the running code's migration head in the same schema as its data."""
    connection = session.connection()
    schema = (connection.get_execution_options().get("schema_translate_map") or {}).get(None)
    if schema is None and connection.dialect.name == "postgresql":
        schema = connection.scalar(text("SELECT current_schema()"))
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    expected = set(ScriptDirectory.from_config(config).get_heads())
    actual = set(
        MigrationContext.configure(
            connection,
            opts={"version_table_schema": schema},
        ).get_current_heads()
    )
    # A stamped head does not prove the objects exist. Check mapped columns without
    # loading customer rows; tolerate extra objects from an additive deployment.
    tables = Base.metadata.tables
    columns = inspect(connection).get_multi_columns(schema=schema, filter_names=list(tables))
    if actual != expected or any(
        not set(table.columns.keys()) <= {c["name"] for c in columns.get((schema, name), ())}
        for name, table in tables.items()
    ):
        raise PreparationError("Database schema is missing or outdated; run preparation again.")


def check_database(session: Session) -> int:
    """Read-only check of schema, demo rows and current, usable policy embeddings."""
    settings = get_settings()
    check_schema(session)
    check_demo_rows(session)
    expected = {
        (section.source, section.section, section.content, settings.embedding_model)
        for section in load_policy_sections(settings.policies_dir)
    }
    rows = list(session.scalars(select(DocChunk)))
    actual = {(row.source, row.section, row.content, row.embedding_model) for row in rows}
    if not expected or actual != expected:
        raise PreparationError("Policy index is missing or stale; run preparation again.")
    try:
        for row in rows:
            normalize_vector(row.embedding)
    except (EmbeddingValidationError, TypeError):
        raise PreparationError("Policy vectors are invalid; run preparation again.") from None
    return len(rows)


def prepare_database(engine: Engine, *, embedder: Embedder | None = None) -> int:
    """Seed only an empty database; preserve all existing operational data."""
    init_db(engine)
    with Session(engine) as session, session.begin():
        if engine.dialect.name == "postgresql":
            session.execute(text("SELECT pg_advisory_xact_lock(71524701)"))
        if session.scalar(select(Customer.id).limit(1)) is None:
            seed_data(session)
        check_demo_rows(session)
        ingest_policies(session=session, embedder=embedder)
        return check_database(session)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check", action="store_true", help="Read-only readiness check; no API calls"
    )
    args = parser.parse_args(argv)
    try:
        settings = get_settings()
        validate_settings(settings, check_only=args.check)
    except ValueError:
        # Pydantic errors can contain input values. Never echo configuration/secrets.
        needed = "VERCEL=1 and an explicit PostgreSQL DATABASE_URL with sslmode=require or stricter"
        needed += (
            ", HTTPS PUBLIC_BASE_URL, HTTPS OIDC_ISSUER, OIDC_CLIENT_ID and OIDC_CLIENT_SECRET "
            "(with LOCAL_DEMO_MODE unset)"
        )
        if not args.check:
            needed += ", LLM_API_KEY and EMBEDDING_API_KEY"
        print(
            f"Hosted settings are incomplete. Set {needed}. See docs/AUTH_SETUP.md.",
            file=sys.stderr,
        )
        return 1
    try:
        engine = get_engine()
        if args.check:
            with Session(engine) as session:
                count = check_database(session)
        else:
            count = prepare_database(engine)
    except PreparationError as error:
        print(str(error), file=sys.stderr)
        return 1
    except Exception as error:
        # Database exceptions may include DSNs/SQL parameters; print the class only.
        print(
            f"Hosted preparation/check failed ({type(error).__name__}). "
            "Check database access, pgvector, API credentials and the policy index.",
            file=sys.stderr,
        )
        return 1
    print(
        f"Hosted database ready: current schema, demo customer/orders "
        f"and {count} current policy sections."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
