"""Track PayPal Sandbox orders and identify the checkout processor."""

import sqlalchemy as sa
from alembic import op

revision = "0037_paypal_sandbox"
down_revision = "0036_cardnet_qa_saved_cards"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("checkout_payments", sa.Column("mode", sa.String(16), server_default="simulated", nullable=False))
    op.create_check_constraint("ck_checkout_payment_mode", "checkout_payments", "mode IN ('simulated', 'paypal_sandbox')")
    op.create_table(
        "paypal_sandbox_orders",
        sa.Column("quote_id", sa.Uuid(), sa.ForeignKey("checkout_quotes.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("order_id", sa.String(64), nullable=False, unique=True),
        sa.Column("approval_url", sa.String(512), nullable=False),
        sa.Column("usd_minor", sa.BigInteger(), nullable=False),
        sa.Column("dop_per_usd", sa.Numeric(12, 6), nullable=False),
        sa.Column("authorization_id", sa.String(64)),
        sa.Column("capture_id", sa.String(64)),
        sa.Column("release_due_at", sa.DateTime(timezone=True)),
        sa.Column("release_fee_minor", sa.BigInteger()),
    )
    op.create_index("ix_paypal_sandbox_orders_release_due_at", "paypal_sandbox_orders", ["release_due_at"])


def downgrade() -> None:
    op.drop_table("paypal_sandbox_orders")
    op.drop_constraint("ck_checkout_payment_mode", "checkout_payments", type_="check")
    op.drop_column("checkout_payments", "mode")
