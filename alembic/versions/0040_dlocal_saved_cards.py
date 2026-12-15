"""Store dLocal card tokens, enrollment sessions, and authorization attempts."""
import sqlalchemy as sa
from alembic import op

revision = "0040_dlocal_saved_cards"
down_revision = "0039_checkout_awaiting_payment"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "dlocal_saved_cards",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("customer_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("encrypted_token", sa.String(768), nullable=False),
        sa.Column("token_digest", sa.String(64), unique=True, nullable=False),
        sa.Column("brand", sa.String(20), nullable=False),
        sa.Column("last4", sa.String(4), nullable=False),
        sa.Column("expiry_month", sa.Integer(), nullable=False),
        sa.Column("expiry_year", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_dlocal_saved_cards_customer_id", "dlocal_saved_cards", ["customer_id"])
    op.create_table(
        "dlocal_card_setups",
        sa.Column("code_digest", sa.String(64), primary_key=True),
        sa.Column("customer_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("card_id", sa.Uuid(), sa.ForeignKey("dlocal_saved_cards.id")),
    )
    op.create_index("ix_dlocal_card_setups_customer_id", "dlocal_card_setups", ["customer_id"])
    op.create_index("ix_dlocal_card_setups_expires_at", "dlocal_card_setups", ["expires_at"])
    op.create_table(
        "dlocal_saved_card_attempts",
        sa.Column("quote_id", sa.Uuid(), sa.ForeignKey("checkout_quotes.id"), primary_key=True),
        sa.Column("card_id", sa.Uuid(), sa.ForeignKey("dlocal_saved_cards.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reconcile_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_dlocal_saved_card_attempts_reconcile_at", "dlocal_saved_card_attempts", ["reconcile_at"])


def downgrade() -> None:
    op.drop_table("dlocal_saved_card_attempts")
    op.drop_table("dlocal_card_setups")
    op.drop_table("dlocal_saved_cards")
