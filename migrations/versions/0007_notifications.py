"""Add a transactional recipient inbox; existing business data is not backfilled."""

import sqlalchemy as sa
from alembic import op

revision = "0007_notifications"
down_revision = "0006_support_inbox"
branch_labels = None
depends_on = None


def _schema(bind):
    if bind.dialect.name != "postgresql":
        return None
    mapping = bind.get_execution_options().get("schema_translate_map") or {}
    return mapping.get(None) or bind.execute(sa.text("SELECT current_schema()")).scalar_one()


def upgrade() -> None:
    schema = _schema(op.get_bind())
    target = f"{schema}.customers.id" if schema else "customers.id"
    op.create_table(
        "notifications",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "customer_id", sa.Integer(), sa.ForeignKey(target, ondelete="CASCADE"), nullable=False
        ),
        sa.Column("event_key", sa.String(64), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("request_kind", sa.String(8), nullable=False),
        sa.Column("request_id", sa.Integer(), nullable=False),
        sa.Column("message", sa.String(200), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("customer_id", "event_key", name="uq_notifications_recipient_event"),
        sa.CheckConstraint(
            "(kind = 'refund_reviewed' AND request_kind = 'refund') OR "
            "(kind IN ('ticket_reply', 'ticket_resolved') AND request_kind = 'ticket')",
            name="notification_kind_matches_target",
        ),
        schema=schema,
    )
    op.create_index(
        "ix_notifications_recipient_id", "notifications", ["customer_id", "id"], schema=schema
    )
    op.create_index(
        "ix_notifications_recipient_unread",
        "notifications",
        ["customer_id", "read_at"],
        schema=schema,
    )


def downgrade() -> None:
    op.drop_table("notifications", schema=_schema(op.get_bind()))
