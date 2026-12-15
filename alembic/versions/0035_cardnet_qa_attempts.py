"""Persist CardNET QA hosted sessions without card data."""

import sqlalchemy as sa
from alembic import op

revision = "0035_cardnet_qa_attempts"
down_revision = "0034_payment_card_display"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "cardnet_qa_attempts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("quote_id", sa.Uuid(), sa.ForeignKey("checkout_quotes.id"), nullable=False, unique=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("session_id", sa.String(100), nullable=False),
        sa.Column("encrypted_session_key", sa.String(512)),
        sa.Column("transaction_number", sa.String(6), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("checked_at", sa.DateTime(timezone=True)),
        sa.Column("response_code", sa.String(2)),
        sa.CheckConstraint("status IN ('pending', 'authorized', 'declined', 'unverified')", name="ck_cardnet_qa_status"),
    )


def downgrade() -> None:
    op.drop_table("cardnet_qa_attempts")
