"""Persist masked evaluator payout accounts and simulated wallet withdrawals."""

import sqlalchemy as sa
from alembic import op

revision = "0019_evaluator_wallet"
down_revision = "0018_center_confirmation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "evaluator_payout_accounts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("evaluator_id", sa.Uuid(), sa.ForeignKey("evaluator_profiles.user_id"), nullable=False),
        sa.Column("bank", sa.String(80), nullable=False),
        sa.Column("holder", sa.String(120), nullable=False),
        sa.Column("account_type", sa.String(8), nullable=False),
        sa.Column("last4", sa.String(4), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("account_type IN ('savings', 'checking') AND last4 ~ '^[0-9]{4}$'",
                           name="ck_evaluator_payout_account"),
    )
    op.create_index("ix_evaluator_payout_accounts_evaluator_id", "evaluator_payout_accounts", ["evaluator_id"])
    op.create_table(
        "evaluator_withdrawals",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("provider_id", sa.Uuid(), sa.ForeignKey("providers.id"), nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("bank", sa.String(80), nullable=False),
        sa.Column("last4", sa.String(4), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("gross_minor", sa.BigInteger(), nullable=False),
        sa.Column("fee_minor", sa.BigInteger(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("gross_minor > 0 AND fee_minor >= 0 AND fee_minor < gross_minor",
                           name="ck_evaluator_withdrawal_amounts"),
    )
    op.create_index("ix_evaluator_withdrawals_provider_currency", "evaluator_withdrawals", ["provider_id", "currency"])
    op.create_table(
        "evaluator_withdrawal_allocations",
        sa.Column("withdrawal_id", sa.Uuid(), sa.ForeignKey("evaluator_withdrawals.id"), primary_key=True),
        sa.Column("checkout_id", sa.Uuid(), sa.ForeignKey("checkout_payments.checkout_id"), primary_key=True),
        sa.Column("gross_minor", sa.BigInteger(), nullable=False),
        sa.Column("fee_minor", sa.BigInteger(), nullable=False),
        sa.CheckConstraint("gross_minor > 0 AND fee_minor >= 0 AND fee_minor <= gross_minor",
                           name="ck_evaluator_withdrawal_allocation"),
    )
    op.create_index("ix_evaluator_withdrawal_allocations_checkout_id", "evaluator_withdrawal_allocations", ["checkout_id"])


def downgrade() -> None:
    op.drop_table("evaluator_withdrawal_allocations")
    op.drop_table("evaluator_withdrawals")
    op.drop_table("evaluator_payout_accounts")
