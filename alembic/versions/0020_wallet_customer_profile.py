"""Merge the evaluator wallet and customer profile migration branches."""

revision = "0020_wallet_customer_profile"
down_revision = ("0019_customer_profile", "0019_evaluator_wallet")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
