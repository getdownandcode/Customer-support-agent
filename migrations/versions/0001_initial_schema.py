"""Initial QuickBite schema, adopting the pre-Alembic seeded schema when compatible.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-31
"""

from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    JSON,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
    inspect,
    text,
)
from sqlalchemy import Enum as SAEnum
from sqlalchemy.engine import Connection

revision = "0001_initial_schema"
down_revision = None
branch_labels = None
depends_on = None

# Frozen snapshot of the schema created by the pre-Alembic seed/create_all setup.
# Historical revisions must not import the mutable application model metadata.
_LEGACY = MetaData()

Table(
    "customers",
    _LEGACY,
    Column("id", Integer, primary_key=True, nullable=False),
    Column("name", String(120), nullable=False),
)

Table(
    "doc_chunks",
    _LEGACY,
    Column("id", Integer, primary_key=True, nullable=False),
    Column("source", String(255), nullable=False),
    Column("section", String(255), nullable=False),
    Column("content", Text, nullable=False),
    Column("embedding_model", String(160), nullable=False),
    Column("embedding", Vector(384).with_variant(JSON(), "sqlite"), nullable=False),
    UniqueConstraint("source", "section", name="unique_policy_section"),
)

Table(
    "orders",
    _LEGACY,
    Column("id", Integer, primary_key=True, nullable=False),
    Column("customer_id", Integer, ForeignKey("customers.id"), nullable=False, index=True),
    Column("restaurant", String(160), nullable=False),
    Column(
        "status",
        SAEnum(
            "placed",
            "preparing",
            "on_the_way",
            "delivered",
            "cancelled",
            name="orderstatus",
            native_enum=False,
            create_constraint=True,
        ),
        nullable=False,
    ),
    Column("delivery_fee", Integer, nullable=False),
    Column("total", Integer, nullable=False),
    Column("placed_at", DateTime(timezone=True), nullable=False),
    Column("eta", DateTime(timezone=True), nullable=False),
    Column("delivered_at", DateTime(timezone=True), nullable=True),
    CheckConstraint("delivery_fee >= 0", name="order_delivery_fee_nonnegative"),
    CheckConstraint("total >= 0", name="order_total_nonnegative"),
)

Table(
    "order_items",
    _LEGACY,
    Column("id", Integer, primary_key=True, nullable=False),
    Column("order_id", Integer, ForeignKey("orders.id"), nullable=False, index=True),
    Column("name", String(160), nullable=False),
    Column("price", Integer, nullable=False),
    Column("qty", Integer, nullable=False),
    CheckConstraint("price >= 0", name="item_price_nonnegative"),
    CheckConstraint("qty > 0", name="item_qty_positive"),
)

Table(
    "refunds",
    _LEGACY,
    Column("id", Integer, primary_key=True, nullable=False),
    Column("order_id", Integer, ForeignKey("orders.id"), nullable=False, index=True),
    Column("amount", Integer, nullable=False),
    Column("reason", String(40), nullable=False),
    Column(
        "status",
        SAEnum(
            "approved",
            "pending",
            "rejected",
            name="refundstatus",
            native_enum=False,
            create_constraint=True,
        ),
        nullable=False,
    ),
    Column("created_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("order_id", name="one_refund_per_order"),
    CheckConstraint("amount >= 0", name="refund_amount_nonnegative"),
)

Table(
    "tickets",
    _LEGACY,
    Column("id", Integer, primary_key=True, nullable=False),
    Column("customer_id", Integer, ForeignKey("customers.id"), nullable=False, index=True),
    Column("order_id", Integer, ForeignKey("orders.id"), nullable=True, index=True),
    Column("summary", Text, nullable=False),
    Column(
        "status",
        SAEnum(
            "open",
            "closed",
            name="ticketstatus",
            native_enum=False,
            create_constraint=True,
        ),
        nullable=False,
    ),
    Column("created_at", DateTime(timezone=True), nullable=False),
)

Table(
    "messages",
    _LEGACY,
    Column("id", Integer, primary_key=True, nullable=False),
    Column("conversation_id", String(64), nullable=False, index=True),
    Column("customer_id", Integer, ForeignKey("customers.id"), nullable=False, index=True),
    Column("role", String(16), nullable=False),
    Column("content", Text, nullable=False),
    Column("meta_json", JSON, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
)


class LegacySchemaError(RuntimeError):
    """The existing database does not match the supported baseline schema."""


def _translated_schema(bind: Connection) -> str | None:
    mapping = bind.get_execution_options().get("schema_translate_map") or {}
    return mapping.get(None)


def _type_signature(value: object) -> str:
    if isinstance(value, Vector):
        return f"VECTOR({value.dim})"
    if isinstance(value, Text):
        return "TEXT"
    if isinstance(value, String):
        return f"VARCHAR({value.length})"
    if isinstance(value, Integer):
        return "INTEGER"
    if isinstance(value, JSON):
        return "JSON"
    if isinstance(value, DateTime):
        return "TIMESTAMP_TZ" if value.timezone else "TIMESTAMP"
    return type(value).__name__.upper()


def _validate_legacy(bind: Connection, schema: str | None) -> None:
    inspector = inspect(bind)
    for table in _LEGACY.sorted_tables:
        actual_columns = {
            column["name"]: column for column in inspector.get_columns(table.name, schema=schema)
        }
        expected_columns = {column.name: column for column in table.columns}
        if set(actual_columns) != set(expected_columns):
            missing = sorted(set(expected_columns) - set(actual_columns))
            unexpected = sorted(set(actual_columns) - set(expected_columns))
            raise LegacySchemaError(
                f"Refusing to stamp incompatible legacy table {table.name}: "
                f"missing columns {missing}, unexpected columns {unexpected}."
            )
        for name, expected in expected_columns.items():
            actual = actual_columns[name]
            expected_type = expected.type
            variants = getattr(expected_type, "_variant_mapping", {})
            if bind.dialect.name in variants:
                expected_type = variants[bind.dialect.name]
            if actual["nullable"] != expected.nullable:
                raise LegacySchemaError(
                    f"Refusing to stamp incompatible legacy column {table.name}.{name}: "
                    "nullability differs."
                )
            if _type_signature(actual["type"]) != _type_signature(expected_type):
                raise LegacySchemaError(
                    f"Refusing to stamp incompatible legacy column {table.name}.{name}: "
                    "type differs."
                )
        actual_pk = inspector.get_pk_constraint(table.name, schema=schema)["constrained_columns"]
        expected_pk = [column.name for column in table.primary_key.columns]
        if list(actual_pk) != expected_pk:
            raise LegacySchemaError(
                f"Refusing to stamp incompatible legacy primary key on {table.name}."
            )
        expected_fks = {
            (column.name, fk.column.table.name, fk.column.name)
            for column in table.columns
            for fk in column.foreign_keys
        }
        actual_fks = {
            (
                foreign_key["constrained_columns"][0],
                foreign_key["referred_table"],
                foreign_key["referred_columns"][0],
            )
            for foreign_key in inspector.get_foreign_keys(table.name, schema=schema)
        }
        if actual_fks != expected_fks:
            raise LegacySchemaError(
                f"Refusing to stamp incompatible legacy foreign keys on {table.name}."
            )
        expected_uniques = {
            (constraint.name, tuple(column.name for column in constraint.columns))
            for constraint in table.constraints
            if isinstance(constraint, UniqueConstraint)
        }
        actual_uniques = {
            (constraint["name"], tuple(constraint["column_names"]))
            for constraint in inspector.get_unique_constraints(table.name, schema=schema)
        }
        if actual_uniques != expected_uniques:
            raise LegacySchemaError(
                f"Refusing to stamp incompatible legacy unique constraints on {table.name}."
            )
        expected_checks = {
            constraint.name
            for constraint in table.constraints
            if isinstance(constraint, CheckConstraint)
        }
        # Enum checks are also CheckConstraints on the table.
        for column in table.columns:
            if isinstance(column.type, SAEnum):
                expected_checks.add(column.type.name)
        actual_checks = {
            constraint["name"]
            for constraint in inspector.get_check_constraints(table.name, schema=schema)
        }
        if not expected_checks <= actual_checks:
            raise LegacySchemaError(
                f"Refusing to stamp incompatible legacy check constraints on {table.name}."
            )
        expected_indexes = {index.name for index in table.indexes}
        actual_indexes = {
            index["name"] for index in inspector.get_indexes(table.name, schema=schema)
        }
        if not expected_indexes <= actual_indexes:
            raise LegacySchemaError(
                f"Refusing to stamp incompatible legacy indexes on {table.name}."
            )


def upgrade() -> None:
    bind = op.get_bind()
    schema = _translated_schema(bind)
    inspector = inspect(bind)
    existing = set(inspector.get_table_names(schema=schema))
    baseline = set(_LEGACY.tables)
    present = existing & baseline
    if present:
        missing = sorted(baseline - present)
        if missing:
            raise LegacySchemaError(
                "Refusing to stamp a partial/incompatible legacy schema: "
                f"missing tables {missing}. Restore the full legacy schema or start "
                "from a separate empty database."
            )
        _validate_legacy(bind, schema)
        return
    if bind.dialect.name == "postgresql":
        bind.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
    _LEGACY.create_all(bind, checkfirst=False)


def downgrade() -> None:
    # Destructive rollback of the baseline schema; back up data first.
    bind = op.get_bind()
    _LEGACY.drop_all(bind, checkfirst=False)
