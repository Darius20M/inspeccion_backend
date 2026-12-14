"""Keep the masked display of the simulated method used for a payment."""

import sqlalchemy as sa
from alembic import op

revision = "0034_payment_card_display"
down_revision = "0033_booking_replacement"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("checkout_payments", sa.Column("method_brand", sa.String(16)))
    op.add_column("checkout_payments", sa.Column("method_last4", sa.String(4)))


def downgrade() -> None:
    op.drop_column("checkout_payments", "method_last4")
    op.drop_column("checkout_payments", "method_brand")
