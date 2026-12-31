"""Initial QuickBite schema, adopting the pre-Alembic seeded schema when compatible.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-31
"""

import re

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


# Frozen check constraint definitions matching the pre-Alembic baseline DDL.
_EXPECTED_CHECKS: dict[str, dict[str, tuple]] = {
    "orders": {
        "order_delivery_fee_nonnegative": ("cmp", "delivery_fee", ">=", "0"),
        "order_total_nonnegative": ("cmp", "total", ">=", "0"),
        "orderstatus": (
            "enum",
            "status",
            ("placed", "preparing", "on_the_way", "delivered", "cancelled"),
        ),
    },
    "order_items": {
        "item_price_nonnegative": ("cmp", "price", ">=", "0"),
        "item_qty_positive": ("cmp", "qty", ">", "0"),
    },
    "refunds": {
        "refund_amount_nonnegative": ("cmp", "amount", ">=", "0"),
        "refundstatus": ("enum", "status", ("approved", "pending", "rejected")),
    },
    "tickets": {
        "ticketstatus": ("enum", "status", ("open", "closed")),
    },
}

_SQL_ENUM_ITEM = re.compile(r"^'([a-z_]+)'$")
_PG_ENUM_ITEM = re.compile(r"^'([a-z_]+)'(?:::(?:character varying|text))?$", re.IGNORECASE)


def _effective_schema(bind: Connection) -> str | None:
    mapping = bind.get_execution_options().get("schema_translate_map") or {}
    schema = mapping.get(None)
    if schema is not None:
        return schema
    if bind.dialect.name == "postgresql":
        current = bind.execute(text("SELECT current_schema()")).scalar_one()
        if current is None:
            raise LegacySchemaError(
                "Refusing to stamp legacy schema: PostgreSQL search_path has no active schema."
            )
        return current
    return None


def _unwrap_outer_parens(expr: str) -> str:
    expr = expr.strip()
    while len(expr) >= 2 and expr[0] == "(" and expr[-1] == ")":
        depth = 0
        wraps_all = True
        for index, char in enumerate(expr):
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
                if depth == 0 and index != len(expr) - 1:
                    wraps_all = False
                    break
        if not wraps_all or depth != 0:
            break
        expr = expr[1:-1].strip()
    return expr


def _parse_enum_literals(raw_items: str, pattern: re.Pattern[str]) -> tuple[str, ...] | None:
    values: list[str] = []
    for part in raw_items.split(","):
        match = pattern.fullmatch(part.strip())
        if match is None:
            return None
        values.append(match.group(1))
    return tuple(values)


def _check_expression_matches(sqltext: str | None, spec: tuple) -> bool:
    if not isinstance(sqltext, str):
        return False
    normalized = _unwrap_outer_parens(" ".join(sqltext.split()))
    kind = spec[0]
    if kind == "cmp":
        _, column, op, value = spec
        pattern = rf"{re.escape(column)}\s*{re.escape(op)}\s*{re.escape(value)}"
        return re.fullmatch(pattern, normalized) is not None
    if kind == "enum":
        _, column, allowed = spec
        sql_in = re.fullmatch(
            rf"{re.escape(column)}\s+IN\s*\(([^()]+)\)",
            normalized,
            flags=re.IGNORECASE,
        )
        if sql_in is not None:
            parsed = _parse_enum_literals(sql_in.group(1), _SQL_ENUM_ITEM)
            return (
                parsed is not None and len(parsed) == len(allowed) and set(parsed) == set(allowed)
            )
        pg_any = re.fullmatch(
            rf"(?:{re.escape(column)}|\({re.escape(column)}\))::text\s*=\s*ANY\s*\(\s*"
            rf"(?:ARRAY\[([^\[\]()]+)\]|\(ARRAY\[([^\[\]()]+)\]\))\s*::text\[\]\s*\)",
            normalized,
            flags=re.IGNORECASE,
        )
        if pg_any is not None:
            raw_items = pg_any.group(1) if pg_any.group(1) is not None else pg_any.group(2)
            parsed = _parse_enum_literals(raw_items, _PG_ENUM_ITEM)
            return (
                parsed is not None and len(parsed) == len(allowed) and set(parsed) == set(allowed)
            )
    return False


def _index_has_extras(index: dict) -> bool:
    options = index.get("dialect_options") or {}
    return bool(
        options.get("postgresql_where")
        or index.get("include_columns")
        or options.get("postgresql_include")
        or index.get("expressions")
        or any(column is None for column in index["column_names"])
    )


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
        expected_referred_schema = schema if bind.dialect.name == "postgresql" else None
        expected_fks = {
            (
                tuple(element.parent.name for element in fk.elements),
                expected_referred_schema,
                fk.elements[0].column.table.name,
                tuple(element.column.name for element in fk.elements),
            )
            for fk in table.foreign_key_constraints
        }
        actual_fks = set()
        for foreign_key in inspector.get_foreign_keys(table.name, schema=schema):
            if foreign_key.get("options"):
                raise LegacySchemaError(
                    f"Refusing to stamp incompatible legacy foreign key options on {table.name}."
                )
            actual_fks.add(
                (
                    tuple(foreign_key["constrained_columns"]),
                    foreign_key.get("referred_schema"),
                    foreign_key["referred_table"],
                    tuple(foreign_key["referred_columns"]),
                )
            )
        if actual_fks != expected_fks:
            raise LegacySchemaError(
                f"Refusing to stamp incompatible legacy foreign keys on {table.name}."
            )
        expected_unique_by_name = {
            constraint.name: tuple(column.name for column in constraint.columns)
            for constraint in table.constraints
            if isinstance(constraint, UniqueConstraint)
        }
        expected_uniques = set(expected_unique_by_name.items())
        actual_uniques = set()
        for constraint in inspector.get_unique_constraints(table.name, schema=schema):
            options = constraint.get("dialect_options") or {}
            if options.get("postgresql_nulls_not_distinct") or options.get("postgresql_include"):
                raise LegacySchemaError(
                    f"Refusing to stamp incompatible legacy unique constraint options "
                    f"on {table.name}."
                )
            actual_uniques.add((constraint["name"], tuple(constraint["column_names"])))
        if actual_uniques != expected_uniques:
            raise LegacySchemaError(
                f"Refusing to stamp incompatible legacy unique constraints on {table.name}."
            )
        expected_checks = _EXPECTED_CHECKS.get(table.name, {})
        actual_checks = {
            constraint["name"]: constraint.get("sqltext")
            for constraint in inspector.get_check_constraints(table.name, schema=schema)
        }
        if set(actual_checks) != set(expected_checks):
            raise LegacySchemaError(
                f"Refusing to stamp incompatible legacy check constraints on {table.name}."
            )
        for name, spec in expected_checks.items():
            if not _check_expression_matches(actual_checks[name], spec):
                raise LegacySchemaError(
                    f"Refusing to stamp incompatible legacy check constraint {table.name}.{name}."
                )
        if bind.dialect.name == "postgresql":
            unvalidated = (
                bind.execute(
                    text(
                        "SELECT c.conname FROM pg_constraint c "
                        "JOIN pg_class t ON t.oid = c.conrelid "
                        "JOIN pg_namespace n ON n.oid = t.relnamespace "
                        "WHERE n.nspname = :schema AND t.relname = :table "
                        "AND c.contype = 'c' AND NOT c.convalidated"
                    ),
                    {"schema": schema, "table": table.name},
                )
                .scalars()
                .all()
            )
            if unvalidated:
                raise LegacySchemaError(
                    f"Refusing to stamp unvalidated legacy check constraints on {table.name}: "
                    f"{sorted(unvalidated)}."
                )
        expected_indexes = {
            (index.name, tuple(column.name for column in index.columns), bool(index.unique))
            for index in table.indexes
        }
        matched_indexes = set()
        for index in inspector.get_indexes(table.name, schema=schema):
            dup = index.get("duplicates_constraint")
            if dup in expected_unique_by_name:
                if (
                    not index.get("unique")
                    or tuple(index["column_names"]) != expected_unique_by_name[dup]
                    or _index_has_extras(index)
                ):
                    raise LegacySchemaError(
                        f"Refusing to stamp incompatible unique constraint index on {table.name}."
                    )
                continue
            signature = (index["name"], tuple(index["column_names"]), bool(index.get("unique")))
            if signature in expected_indexes:
                if _index_has_extras(index):
                    raise LegacySchemaError(
                        f"Refusing to stamp incompatible legacy index {index['name']} "
                        f"on {table.name}."
                    )
                matched_indexes.add(signature)
            elif index.get("unique"):
                raise LegacySchemaError(
                    f"Refusing to stamp unexpected unique index {index['name']} on {table.name}."
                )
        if matched_indexes != expected_indexes:
            raise LegacySchemaError(
                f"Refusing to stamp incompatible legacy indexes on {table.name}."
            )


def upgrade() -> None:
    bind = op.get_bind()
    schema = _effective_schema(bind)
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
