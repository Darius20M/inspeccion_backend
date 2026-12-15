"""Add dLocal Go checkout and manual test settlements."""

import sqlalchemy as sa
from alembic import op

revision = "0038_dlocal_go_sandbox"
down_revision = "0037_paypal_sandbox"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("checkout_payments", "mode", type_=sa.String(24), existing_type=sa.String(16))
    op.drop_constraint("ck_checkout_payment_mode", "checkout_payments", type_="check")
    op.create_check_constraint("ck_checkout_payment_mode", "checkout_payments",
                               "mode IN ('simulated', 'paypal_sandbox', 'dlocal_go_sandbox')")
    op.create_table(
        "dlocal_go_sandbox_orders",
        sa.Column("quote_id", sa.Uuid(), sa.ForeignKey("checkout_quotes.id"), primary_key=True),
        sa.Column("order_id", sa.String(80), unique=True, nullable=False),
        sa.Column("approval_url", sa.String(512), nullable=False),
        sa.Column("amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("release_due_at", sa.DateTime(timezone=True)),
        sa.Column("release_fee_minor", sa.BigInteger()),
    )
    op.create_index("ix_dlocal_go_sandbox_orders_release_due_at", "dlocal_go_sandbox_orders", ["release_due_at"])
    op.create_table(
        "manual_test_settlements",
        sa.Column("checkout_id", sa.Uuid(), sa.ForeignKey("checkout_payments.checkout_id"), primary_key=True),
        sa.Column("provider_id", sa.Uuid(), sa.ForeignKey("providers.id"), nullable=False),
        sa.Column("amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("approved_at", sa.DateTime(timezone=True)),
        sa.Column("paid_at", sa.DateTime(timezone=True)),
        sa.Column("bank_reference", sa.String(100), unique=True),
    )
    op.create_index("ix_manual_test_settlements_provider_id", "manual_test_settlements", ["provider_id"])


def downgrade() -> None:
    op.create_check_constraint("ck_checkout_payment_mode_legacy", "checkout_payments",
                               "mode IN ('simulated', 'paypal_sandbox')")
    op.drop_table("manual_test_settlements")
    op.drop_table("dlocal_go_sandbox_orders")
    op.drop_constraint("ck_checkout_payment_mode", "checkout_payments", type_="check")
    op.execute("ALTER TABLE checkout_payments RENAME CONSTRAINT ck_checkout_payment_mode_legacy TO ck_checkout_payment_mode")
    op.alter_column("checkout_payments", "mode", type_=sa.String(16), existing_type=sa.String(24))
