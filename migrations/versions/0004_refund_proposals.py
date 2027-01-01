"""Add customer-bound, expiring refund proposals with saved execution results."""

import sqlalchemy as sa
from alembic import op

revision = "0004_refund_proposals"
down_revision = "0003_auth_sessions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "refund_proposals",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("customer_id", sa.Integer(), sa.ForeignKey("customers.id"), nullable=False),
        sa.Column("order_id", sa.Integer(), sa.ForeignKey("orders.id"), nullable=False),
        sa.Column("reason", sa.String(40), nullable=False),
        sa.Column("item_ids_json", sa.JSON(), nullable=False),
        sa.Column("evaluation_json", sa.JSON(), nullable=False),
        sa.Column("order_snapshot_json", sa.JSON(), nullable=False),
        sa.Column("explanation", sa.Text(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="open"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("confirmed_at", sa.DateTime(timezone=True)),
        sa.Column("result_refund_id", sa.Integer(), sa.ForeignKey("refunds.id")),
        sa.Column("result_ticket_id", sa.Integer(), sa.ForeignKey("tickets.id")),
        sa.Column("result_json", sa.JSON()),
        sa.UniqueConstraint("token_hash", name="unique_refund_proposal_token_hash"),
        sa.CheckConstraint(
            "status IN ('open', 'consumed', 'expired', 'stale')", name="proposal_status_valid"
        ),
    )
    for column in ("customer_id", "order_id", "expires_at"):
        op.create_index(f"ix_refund_proposals_{column}", "refund_proposals", [column])


def downgrade() -> None:
    op.drop_table("refund_proposals")
