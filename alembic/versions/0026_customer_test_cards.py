import sqlalchemy as sa
from alembic import op

revision = "0026_customer_test_cards"
down_revision = "0025_checkout_meeting_address"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "customer_test_cards",
        sa.Column("customer_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("card_code", sa.String(32), primary_key=True),
    )


def downgrade() -> None:
    op.drop_table("customer_test_cards")
