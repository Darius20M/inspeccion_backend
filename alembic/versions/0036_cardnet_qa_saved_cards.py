"""Store only CardNET QA card tokens and display metadata."""

import sqlalchemy as sa
from alembic import op

revision = "0036_cardnet_qa_saved_cards"
down_revision = "0035_cardnet_qa_attempts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "cardnet_qa_accounts",
        sa.Column("customer_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("gateway_customer_id", sa.BigInteger(), unique=True, nullable=False),
        sa.Column("default_profile_id", sa.BigInteger()),
    )
    op.create_table(
        "cardnet_qa_cards",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("customer_id", sa.Uuid(), sa.ForeignKey("cardnet_qa_accounts.customer_id", ondelete="CASCADE"), nullable=False),
        sa.Column("gateway_profile_id", sa.BigInteger(), nullable=False),
        sa.Column("encrypted_token", sa.String(512), nullable=False),
        sa.Column("brand", sa.String(24), nullable=False),
        sa.Column("last4", sa.String(4), nullable=False),
        sa.Column("expiry_month", sa.Integer(), nullable=False),
        sa.Column("expiry_year", sa.Integer(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.UniqueConstraint("customer_id", "gateway_profile_id", name="uq_cardnet_qa_card_profile"),
        sa.CheckConstraint("expiry_month BETWEEN 1 AND 12", name="ck_cardnet_qa_card_month"),
    )


def downgrade() -> None:
    op.drop_table("cardnet_qa_cards")
    op.drop_table("cardnet_qa_accounts")
