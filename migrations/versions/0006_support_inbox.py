"""Add handoff linkage, staff assignment and ticket replies/notes for the inbox."""

import sqlalchemy as sa
from alembic import op

revision = "0006_support_inbox"
down_revision = "0005_request_events"
branch_labels = None
depends_on = None

_OLD_CHECK = (
    "(refund_id IS NOT NULL AND ticket_id IS NULL "
    "AND status IN ('pending', 'approved', 'rejected') "
    "AND kind IN ('created', 'reviewed')) "
    "OR (ticket_id IS NOT NULL AND refund_id IS NULL "
    "AND status IN ('open', 'closed') AND kind IN ('created', 'closed'))"
)
_NEW_CHECK = (
    "(refund_id IS NOT NULL AND ticket_id IS NULL "
    "AND status IN ('pending', 'approved', 'rejected') "
    "AND kind IN ('created', 'reviewed')) "
    "OR (ticket_id IS NOT NULL AND refund_id IS NULL "
    "AND status IN ('open', 'closed') "
    "AND kind IN ('created', 'closed', 'reopened'))"
)


def _effective_schema(bind) -> str | None:
    if bind.dialect.name != "postgresql":
        return None
    mapping = bind.get_execution_options().get("schema_translate_map") or {}
    schema = mapping.get(None)
    if schema is not None:
        return schema
    return bind.execute(sa.text("SELECT current_schema()")).scalar_one()


def _qualified(bind, table: str) -> str:
    schema = _effective_schema(bind)
    if schema is None:
        return table
    preparer = bind.dialect.identifier_preparer
    return f"{preparer.quote(schema)}.{preparer.quote(table)}"


def _fk_target(bind, table_column: str) -> str:
    schema = _effective_schema(bind)
    if schema is None:
        return table_column
    table, column = table_column.split(".", 1)
    preparer = bind.dialect.identifier_preparer
    return f"{preparer.quote(schema)}.{preparer.quote(table)}.{column}"


def upgrade() -> None:
    bind = op.get_bind()
    schema = _effective_schema(bind)
    postgresql = bind.dialect.name == "postgresql"

    if postgresql:
        op.add_column(
            "tickets",
            sa.Column("origin_conversation_id", sa.String(64), nullable=True),
            schema=schema,
        )
        op.add_column(
            "tickets",
            sa.Column("origin_message_id", sa.Integer(), nullable=True),
            schema=schema,
        )
        op.add_column(
            "tickets",
            sa.Column("assigned_identity_id", sa.Integer(), nullable=True),
            schema=schema,
        )
        op.add_column(
            "tickets",
            sa.Column("assigned_at", sa.DateTime(timezone=True), nullable=True),
            schema=schema,
        )
        op.create_foreign_key(
            "fk_tickets_origin_message",
            "tickets",
            "messages",
            ["origin_message_id"],
            ["id"],
            ondelete="SET NULL",
            source_schema=schema,
            referent_schema=schema,
        )
        op.create_foreign_key(
            "fk_tickets_assigned_identity",
            "tickets",
            "identities",
            ["assigned_identity_id"],
            ["id"],
            source_schema=schema,
            referent_schema=schema,
        )
    else:
        # SQLite cannot add table constraints or rebuild a parent table while child
        # rows exist, so add the columns with inline foreign keys directly.
        for statement in (
            "ALTER TABLE tickets ADD COLUMN origin_conversation_id VARCHAR(64)",
            "ALTER TABLE tickets ADD COLUMN origin_message_id INTEGER "
            "REFERENCES messages (id) ON DELETE SET NULL",
            "ALTER TABLE tickets ADD COLUMN assigned_identity_id INTEGER "
            "REFERENCES identities (id)",
            "ALTER TABLE tickets ADD COLUMN assigned_at DATETIME",
        ):
            op.execute(statement)
    op.create_index(
        "ix_tickets_origin_conversation_id",
        "tickets",
        ["origin_conversation_id"],
        schema=schema,
    )
    op.create_index(
        "ix_tickets_assigned_identity_id",
        "tickets",
        ["assigned_identity_id"],
        schema=schema,
    )

    op.create_table(
        "ticket_messages",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("ticket_id", sa.Integer(), nullable=False),
        sa.Column("author_type", sa.String(16), nullable=False),
        sa.Column("author_staff_id", sa.Integer(), nullable=True),
        sa.Column("visibility", sa.String(16), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["ticket_id"], [_fk_target(bind, "tickets.id")], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["author_staff_id"], [_fk_target(bind, "identities.id")]),
        sa.CheckConstraint(
            "author_type IN ('staff', 'customer')", name="ticket_message_author_valid"
        ),
        sa.CheckConstraint(
            "visibility IN ('public', 'private')", name="ticket_message_visibility_valid"
        ),
        sa.CheckConstraint(
            "visibility = 'public' OR author_type = 'staff'",
            name="private_note_staff_only",
        ),
        schema=schema,
    )
    op.create_index(
        "ix_ticket_messages_ticket_id",
        "ticket_messages",
        ["ticket_id"],
        schema=schema,
    )

    if postgresql:
        op.drop_constraint(
            "request_event_target_valid", "request_events", type_="check", schema=schema
        )
        op.create_check_constraint(
            "request_event_target_valid", "request_events", _NEW_CHECK, schema=schema
        )
    else:
        with op.batch_alter_table("request_events", recreate="always") as batch:
            batch.drop_constraint("request_event_target_valid", type_="check")
            batch.create_check_constraint("request_event_target_valid", _NEW_CHECK)


def downgrade() -> None:
    bind = op.get_bind()
    schema = _effective_schema(bind)
    postgresql = bind.dialect.name == "postgresql"

    # Refuse destructive downgrade: archive/restore a matched code+DB snapshot offline instead.
    if bind.scalar(sa.text(f"SELECT count(*) FROM {_qualified(bind, 'ticket_messages')}")):
        raise RuntimeError(
            "Refusing populated inbox downgrade; archive and restore a matched snapshot"
        )
    if bind.scalar(
        sa.text(
            f"SELECT count(*) FROM {_qualified(bind, 'request_events')} WHERE kind = 'reopened'"
        )
    ):
        raise RuntimeError(
            "Refusing reopened history downgrade; archive and restore a matched snapshot"
        )
    if bind.scalar(
        sa.text(
            f"SELECT count(*) FROM {_qualified(bind, 'tickets')} "
            "WHERE origin_conversation_id IS NOT NULL OR origin_message_id IS NOT NULL "
            "OR assigned_at IS NOT NULL OR assigned_identity_id IS NOT NULL"
        )
    ):
        raise RuntimeError("Refusing populated linkage downgrade; archive a matched snapshot")
    if postgresql:
        op.drop_constraint(
            "request_event_target_valid", "request_events", type_="check", schema=schema
        )
        op.create_check_constraint(
            "request_event_target_valid", "request_events", _OLD_CHECK, schema=schema
        )
    else:
        with op.batch_alter_table("request_events", recreate="always") as batch:
            batch.drop_constraint("request_event_target_valid", type_="check")
            batch.create_check_constraint("request_event_target_valid", _OLD_CHECK)

    op.drop_index("ix_ticket_messages_ticket_id", table_name="ticket_messages", schema=schema)
    op.drop_table("ticket_messages", schema=schema)
    op.drop_index("ix_tickets_assigned_identity_id", table_name="tickets", schema=schema)
    op.drop_index("ix_tickets_origin_conversation_id", table_name="tickets", schema=schema)
    if postgresql:
        op.drop_constraint(
            "fk_tickets_assigned_identity", "tickets", type_="foreignkey", schema=schema
        )
        op.drop_constraint(
            "fk_tickets_origin_message", "tickets", type_="foreignkey", schema=schema
        )
    if postgresql:
        op.drop_column("tickets", "assigned_at", schema=schema)
        op.drop_column("tickets", "assigned_identity_id", schema=schema)
        op.drop_column("tickets", "origin_message_id", schema=schema)
        op.drop_column("tickets", "origin_conversation_id", schema=schema)
    else:
        for statement in (
            "ALTER TABLE tickets DROP COLUMN assigned_at",
            "ALTER TABLE tickets DROP COLUMN assigned_identity_id",
            "ALTER TABLE tickets DROP COLUMN origin_message_id",
            "ALTER TABLE tickets DROP COLUMN origin_conversation_id",
        ):
            op.execute(statement)
