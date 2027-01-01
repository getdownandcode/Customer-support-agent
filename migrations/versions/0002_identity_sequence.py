"""Add verified identity mappings and repair the explicit-seed customer sequence.

Revision ID: 0002_identity_sequence
Revises: 0001_initial_schema
Create Date: 2026-12-31
"""

import sqlalchemy as sa
from alembic import op

revision = "0002_identity_sequence"
down_revision = "0001_initial_schema"
branch_labels = None
depends_on = None


def _effective_schema(bind) -> str | None:
    mapping = bind.get_execution_options().get("schema_translate_map") or {}
    schema = mapping.get(None)
    if schema is not None:
        return schema
    current = bind.execute(sa.text("SELECT current_schema()")).scalar_one()
    if current is None:
        raise RuntimeError(
            "Refusing to synchronize customer sequence: PostgreSQL search_path has no active "
            "schema."
        )
    return current


def _sync_customer_sequence(bind) -> None:
    if bind.dialect.name != "postgresql":
        return
    schema = _effective_schema(bind)
    preparer = bind.dialect.identifier_preparer
    table_ref = f"{preparer.quote(schema)}.{preparer.quote('customers')}"
    # Serialize against concurrent inserts/updates/deletes before inspecting MAX(id)
    # and sequence state so allocated IDs can never collide with new rows.
    bind.execute(sa.text(f"LOCK TABLE {table_ref} IN SHARE ROW EXCLUSIVE MODE"))
    sequence = bind.execute(
        sa.text("SELECT pg_get_serial_sequence(:table_name, 'id')"),
        {"table_name": table_ref},
    ).scalar_one()
    if sequence is None:
        raise RuntimeError(
            "Refusing to guess customer ID allocation: customers.id has no owned sequence."
        )
    seq_schema, seq_name = bind.execute(
        sa.text(
            "SELECT n.nspname, c.relname "
            "FROM pg_class c "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE c.oid = CAST(:sequence AS regclass)"
        ),
        {"sequence": sequence},
    ).one()
    seq_ref = f"{preparer.quote(seq_schema)}.{preparer.quote(seq_name)}"
    last_value, is_called = bind.execute(
        sa.text(f"SELECT last_value, is_called FROM {seq_ref}")
    ).one()
    next_value = last_value if not is_called else last_value + 1
    max_id = bind.execute(sa.text(f"SELECT MAX(id) FROM {table_ref}")).scalar_one()
    # Advance forward only; never rewind a sequence that is already ahead.
    if max_id is None or max_id < 1:
        if next_value < 1:
            bind.execute(
                sa.text("SELECT setval(CAST(:sequence AS regclass), 1, false)"),
                {"sequence": sequence},
            )
    elif next_value <= max_id:
        bind.execute(
            sa.text("SELECT setval(CAST(:sequence AS regclass), :value, true)"),
            {"sequence": sequence, "value": max_id},
        )


def upgrade() -> None:
    op.create_table(
        "identities",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("issuer", sa.String(length=255), nullable=False),
        sa.Column("subject", sa.String(length=255), nullable=False),
        sa.Column("customer_id", sa.Integer(), sa.ForeignKey("customers.id"), nullable=False),
        sa.Column(
            "role",
            sa.Enum(
                "customer",
                "staff",
                name="identityrole",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
            server_default="customer",
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint("issuer", "subject", name="unique_identity_issuer_subject"),
    )
    op.create_index("ix_identities_customer_id", "identities", ["customer_id"])
    _sync_customer_sequence(op.get_bind())


def downgrade() -> None:
    op.drop_index("ix_identities_customer_id", table_name="identities")
    op.drop_table("identities")
