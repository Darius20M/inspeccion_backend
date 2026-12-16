"""Record optional issuer metadata for the saved card wallet."""

import sqlalchemy as sa
from alembic import op

revision = "0044_card_issuer"
down_revision = "0043_cancellation_policy"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("dlocal_saved_cards", sa.Column("issuer", sa.String(length=24), nullable=True))


def downgrade() -> None:
    op.drop_column("dlocal_saved_cards", "issuer")
