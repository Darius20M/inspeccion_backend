"""Record pending card cancellations and saved cardholder names."""

import sqlalchemy as sa
from alembic import op

revision = "0042_card_payment_management"
down_revision = "0041_public_provider_details"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("dlocal_go_sandbox_orders", sa.Column("merchant_reference", sa.String(80)))
    op.add_column("dlocal_go_sandbox_orders", sa.Column("cancel_requested_at", sa.DateTime(timezone=True)))
    op.add_column("dlocal_saved_cards", sa.Column("holder_name", sa.String(257)))
    op.create_table(
        "dlocal_abandoned_orders",
        sa.Column("order_id", sa.String(80), primary_key=True),
        sa.Column("quote_id", sa.Uuid(), sa.ForeignKey("checkout_quotes.id"), nullable=False),
        sa.Column("amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("merchant_reference", sa.String(80)),
        sa.Column("reconcile_at", sa.DateTime(timezone=True)),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_dlocal_abandoned_orders_reconcile_at", "dlocal_abandoned_orders", ["reconcile_at"])


def downgrade() -> None:
    op.drop_table("dlocal_abandoned_orders")
    op.drop_column("dlocal_saved_cards", "holder_name")
    op.drop_column("dlocal_go_sandbox_orders", "cancel_requested_at")
    op.drop_column("dlocal_go_sandbox_orders", "merchant_reference")
