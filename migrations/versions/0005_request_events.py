"""Persist request events without inventing history for existing records."""

import sqlalchemy as sa
from alembic import op

revision = "0005_request_events"
down_revision = "0004_refund_proposals"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "request_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("refund_id", sa.Integer(), sa.ForeignKey("refunds.id")),
        sa.Column("ticket_id", sa.Integer(), sa.ForeignKey("tickets.id")),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("customer_message", sa.Text(), nullable=False),
        sa.Column("private_note", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "(refund_id IS NOT NULL AND ticket_id IS NULL "
            "AND status IN ('pending', 'approved', 'rejected') "
            "AND kind IN ('created', 'reviewed')) "
            "OR (ticket_id IS NOT NULL AND refund_id IS NULL "
            "AND status IN ('open', 'closed') AND kind IN ('created', 'closed'))",
            name="request_event_target_valid",
        ),
    )
    for column in ("refund_id", "ticket_id"):
        op.create_index(f"ix_request_events_{column}", "request_events", [column])


def downgrade() -> None:
    op.drop_table("request_events")
